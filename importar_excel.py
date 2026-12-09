from __future__ import annotations

import argparse
import csv
import hashlib
import os
import re
from functools import lru_cache
from itertools import chain, islice
import shutil
import time
import unicodedata
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, Iterator, Optional

import pandas as pd
import requests
from dotenv import load_dotenv
from lxml import etree
from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel

BASE_DIR = Path(__file__).resolve().parent
DADOS_DIR = BASE_DIR / "dados"
SEM_DIR = DADOS_DIR / "sem_mov"
RET_DIR = DADOS_DIR / "retidos"
GESTAO_PADRAO = DADOS_DIR / "Gestão de colaboradores.xlsx"
CACHE_ZIP_DIR = DADOS_DIR / ".extraidos_importacao"

load_dotenv(BASE_DIR / ".env")

API_URL = os.getenv("JT_API_URL", "https://jt-api.rockettechbr.com.br").rstrip("/")
API_KEY = os.getenv("JT_API_KEY", "").strip()
API_TIMEOUT = float(os.getenv("JT_API_TIMEOUT", "120"))
BATCH_SIZE = max(100, int(os.getenv("JT_IMPORT_BATCH", "3000")))

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
MESES = {
    "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4,
    "maio": 5, "junho": 6, "julho": 7, "agosto": 8, "setembro": 9,
    "outubro": 10, "novembro": 11, "dezembro": 12,
}


# -----------------------------------------------------------------------------
# Utilidades
# -----------------------------------------------------------------------------

def norm_codigo(v) -> str:
    if v is None:
        return ""
    s = str(v).strip()
    if s.endswith(".0"):
        s = s[:-2]
    return s


def texto(v) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    return str(v).strip()


def normalizar(v) -> str:
    s = texto(v).lower()
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"\s+", " ", s).strip()
    return s


def num_pedidos(v) -> int:
    try:
        return int(float(str(v or "0").replace(",", ".")))
    except (ValueError, TypeError):
        return 0


def aging_sem_mov(label: str) -> Optional[int]:
    """Converte os formatos de Aging usados nas diferentes exportações de Sem Mov.

    Exemplos aceitos: ``Exceed 3 day``, ``3 days``, ``3 dias``, ``3天``,
    ``acima de 3 dias`` e valores numéricos simples.
    """
    s = texto(label)
    if not s:
        return None

    s_norm = normalizar(s)

    # Formato clássico da base antiga.
    m = re.search(r"exceed(?:ed)?\s*(\d+)\s*day", s_norm, flags=re.I)
    if m:
        # 'Exceed 3 day' significa mais de 3 dias, logo pelo menos 4.
        return int(m.group(1)) + 1

    # Faixas como 3-5 dias / 3~5 days: usa o início da faixa.
    m = re.search(r"(?<!\d)(\d+)\s*[-~a]\s*(\d+)", s_norm)
    if m:
        return int(m.group(1))

    # Expressões de limite estrito: 'acima de 3 dias' representa 4+.
    limite_estrito = re.search(
        r"(?:acima|mais|maior|over|above|超过)\s*(?:de|than)?\s*(\d+)\s*(?:dia|dias|day|days|天)",
        s_norm, flags=re.I,
    )
    if limite_estrito:
        return int(limite_estrito.group(1)) + 1

    m = re.search(r"(?<!\d)(\d+)\s*(?:dia|dias|day|days|天)(?!\d)", s_norm, flags=re.I)
    if m:
        return int(m.group(1))

    # Alguns arquivos trazem apenas o número de dias na coluna Aging.
    try:
        n = float(s.replace(",", "."))
        if 0 <= n <= 365:
            return int(n)
    except (ValueError, TypeError):
        pass

    return None


def aging_retidos(label: str) -> Optional[int]:
    """Lê retenção em chinês, português, inglês ou número de dias.

    Ex.: '3天滞留', '超15天', '5 dias', 'Exceed 3 day', '12'.
    """
    s = texto(label)
    if not s:
        return None
    m = re.search(r"超\s*(\d+)\s*天", s)
    if m:
        return int(m.group(1)) + 1
    m = re.search(r"(\d+)\s*天滞留", s)
    if m:
        return int(m.group(1))
    return aging_sem_mov(s)


def data_exportacao_nome(path: Path) -> Optional[date]:
    """Lê a data do carimbo de 14 dígitos apenas para CONFERÊNCIA.

    Ex.: ...33620020261104091316.xlsx foi exportado em 04/11/2026.
    Essa não é necessariamente a data operacional do indicador.
    """
    nome = path.name
    m = re.search(
        r"(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])"
        r"([01]\d|2[0-3])([0-5]\d)([0-5]\d)(?!\d)",
        nome,
    )
    if m is None:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def data_explicita_do_nome(path: Path) -> Optional[date]:
    """Lê apenas datas que claramente fazem parte do nome lógico do arquivo.

    Não usa o timestamp compacto de exports como ...20261102160606.xlsx, porque
    esse timestamp é a data de download/exportação e não necessariamente o dia
    operacional do indicador.
    """
    # Windows pode acrescentar '.xlsx' duas vezes ao renomear arquivos.
    # Path.stem sozinho deixaria '30.10.xlsx' e esconderia a data lógica.
    stem = path.stem
    while stem.lower().endswith(".xlsx"):
        stem = stem[:-5]
    nome = normalizar(stem.replace("_", " "))

    m = re.search(
        r"(janeiro|fevereiro|marco|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro)"
        r"[\s.-]+(\d{1,2})[\s.-]+(20\d{2})",
        nome,
    )
    if m:
        return date(int(m.group(3)), MESES[m.group(1)], int(m.group(2)))

    # YYYY-MM-DD / YYYY_MM_DD / YYYY.MM.DD
    m = re.search(r"(?<!\d)(20\d{2})[-_. ](0?[1-9]|1[0-2])[-_. ]([0-2]?\d|3[01])(?!\d)", stem)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    # DD-MM-YYYY / DD_MM_YYYY / DD.MM.YYYY
    m = re.search(r"(?<!\d)([0-2]?\d|3[01])[-_. ](0?[1-9]|1[0-2])[-_. ](20\d{2})(?!\d)", stem)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))

    # Arquivos operacionais como "retido 27.10.xlsx".
    m = re.search(r"(?<!\d)([0-2]?\d|3[01])[.-](0?[1-9]|1[0-2])(?![.\d])", stem)
    if m:
        hoje = date.today()
        candidato = date(hoje.year, int(m.group(2)), int(m.group(1)))
        # Evita escolher dezembro do ano seguinte quando estamos no começo de janeiro.
        if candidato > hoje + timedelta(days=40):
            candidato = date(hoje.year - 1, candidato.month, candidato.day)
        return candidato

    return None


# -----------------------------------------------------------------------------
# Gestão
# -----------------------------------------------------------------------------

def carregar_gestao(path: Path) -> Dict[str, dict]:
    """Carrega TODAS as bases por código, sem inventar responsáveis ambíguos.

    S/C = Supervisor ou Coordenador se Supervisor estiver vazio.
    Quando houver duplicidade contraditória, preserva somente os campos
    consensuais e deixa em branco o campo sem confirmação (ex.: R/M 961606).
    A publicação da dimensão é mais rigorosa e exige --pular-conflitos.
    """
    if not path.exists():
        raise FileNotFoundError(f"Gestão de colaboradores não encontrada: {path}")

    # Algumas exportações JMS declaram dimensão XLSX como A1, e o pandas não lê
    # as colunas seguintes. Releia a aba após resetar a dimensão.
    try:
        df = pd.read_excel(path, dtype=str)
    except Exception:
        df = pd.DataFrame()
    if "Estação No." not in df.columns:
        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            nome_aba = "Responsáveis atuais" if "Responsáveis atuais" in wb.sheetnames else wb.sheetnames[0]
            ws = wb[nome_aba]
            ws.reset_dimensions()
            linhas = ws.iter_rows(values_only=True)
            cabecalhos = next(linhas, None)
            if cabecalhos:
                nomes = [texto(v) for v in cabecalhos]
                registros = [
                    {nomes[i]: texto(v) if v is not None else "" for i, v in enumerate(row) if i < len(nomes) and nomes[i]}
                    for row in linhas
                ]
                df = pd.DataFrame(registros)
        finally:
            wb.close()

    # Formato atual do JMS: RM e Coordenador/Supervisor.
    if "Responsável da Região" not in df.columns and "RM" in df.columns:
        df["Responsável da Região"] = df["RM"]
    if "Coordenador/Supervisor" in df.columns:
        combinado = df["Coordenador/Supervisor"]
        if "Coordenador" not in df.columns:
            df["Coordenador"] = combinado
        if "Supervisor" not in df.columns:
            df["Supervisor"] = combinado

    obrig = ["Estação No.", "Estado(UF)", "Responsável da Região", "Coordenador", "Supervisor"]
    faltantes = [c for c in obrig if c not in df.columns]
    if faltantes:
        raise ValueError(f"Colunas ausentes na Gestão: {faltantes}")

    grupos: Dict[str, list[dict]] = {}
    for _, row in df.iterrows():
        codigo = norm_codigo(row.get("Estação No."))
        if not codigo or codigo.lower() in ("nan", "none"):
            continue
        coord = texto(row.get("Coordenador"))
        sup = texto(row.get("Supervisor"))
        grupos.setdefault(codigo, []).append({
            "base_nome_gestao": texto(row.get("Nome da base")),
            "uf": texto(row.get("Estado(UF)")),
            "rm": texto(row.get("Responsável da Região")),
            "sc": sup or coord,
            "regional": texto(row.get("Regional")),
        })

    mapa: Dict[str, dict] = {}
    duplicados = 0
    ambiguos: Dict[str, list[str]] = {}
    campos = ("base_nome_gestao", "uf", "rm", "sc", "regional")
    for codigo, opcoes in grupos.items():
        if len(opcoes) > 1:
            duplicados += 1
        escolhido = {}
        for campo in campos:
            valores = [item.get(campo, "") for item in opcoes if texto(item.get(campo))]
            diferentes = {normalizar(v) for v in valores}
            if len(diferentes) > 1:
                escolhido[campo] = ""
                ambiguos.setdefault(codigo, []).append(campo)
            else:
                escolhido[campo] = valores[0] if valores else ""
        mapa[codigo] = escolhido
    if duplicados:
        print(f"  Gestão: {duplicados} códigos repetidos, consolidados por código.", flush=True)
    for codigo, campos_conflitantes in sorted(ambiguos.items()):
        print(
            f"  ATENÇÃO Gestão {codigo}: divergência em "
            f"{', '.join(campos_conflitantes)}. "
            "Campo(s) indefinido(s) ficaram vazios; confirmar responsável.",
            flush=True,
        )
    return mapa

# -----------------------------------------------------------------------------
# Leitura XLSX por XML (streaming)
# -----------------------------------------------------------------------------

def _cell_value(cell) -> str:
    tipo = cell.get("t")
    if tipo == "inlineStr":
        return "".join((t.text or "") for t in cell.findall(".//" + NS + "t"))
    v = cell.find(NS + "v")
    return "" if v is None else (v.text or "")


def _col(ref: str) -> str:
    m = re.match(r"([A-Z]+)", ref or "")
    return m.group(1) if m else ""


def _shared_strings(z: zipfile.ZipFile) -> list[str]:
    strings: list[str] = []
    if "xl/sharedStrings.xml" not in z.namelist():
        return strings
    with z.open("xl/sharedStrings.xml") as sf:
        for _, elem in etree.iterparse(sf, events=("end",), tag=NS + "si"):
            strings.append("".join(elem.itertext()))
            elem.clear()
            while elem.getprevious() is not None:
                del elem.getparent()[0]
    return strings


def _valor_cell(cell, strings: list[str]) -> str:
    value = _cell_value(cell)
    if cell.get("t") == "s" and value:
        try:
            return strings[int(value)]
        except (ValueError, IndexError):
            return value
    return value


def _sheet_paths(z: zipfile.ZipFile) -> list[str]:
    def chave(nome: str):
        m = re.search(r"sheet(\d+)\.xml$", nome)
        return int(m.group(1)) if m else 999999
    return sorted(
        [n for n in z.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")],
        key=chave,
    )


def iter_xlsx(path: Path, colunas: set[str]) -> Iterator[dict]:
    """Compatibilidade com o layout SEM MOV antigo, usando a primeira worksheet."""
    with zipfile.ZipFile(path) as z:
        sheets = _sheet_paths(z)
        if not sheets:
            raise ValueError(f"Planilha sem worksheet: {path.name}")
        strings = _shared_strings(z)
        with z.open(sheets[0]) as f:
            context = etree.iterparse(f, events=("end",), tag=NS + "row")
            for _, row in context:
                if row.get("r") == "1":
                    row.clear()
                    continue
                out = {}
                for cell in row.findall(NS + "c"):
                    c = _col(cell.get("r", ""))
                    if c in colunas:
                        out[c] = _valor_cell(cell, strings)
                if out:
                    yield out
                row.clear()
                while row.getprevious() is not None:
                    del row.getparent()[0]



# SEM MOV JMS 2026 (layout acordado pela operacao).
# Colunas C, I, J e N nao participam de NENHUMA decisao do indicador.
SEM_MOV_COLUNAS = {
    "data_operacional": "A",
    "remessa": "B",
    "motivo_1": "K",
    "ultima_movimentacao": "M",
    "aging_label": "O",
    "unidade_responsavel": "U",
}


def _ler_amostra_sem_mov(z, aba, strings, max_linhas=100):
    cabecalho = {}
    completas = 0
    total = 0
    colunas = set(SEM_MOV_COLUNAS.values())
    with z.open(aba) as f:
        for _, row in etree.iterparse(f, events=("end",), tag=NS + "row"):
            nr = int(row.get("r") or 0)
            dados = {}
            for cell in row.findall(NS + "c"):
                col = _col(cell.get("r", ""))
                if col in colunas:
                    dados[col] = _valor_cell(cell, strings)
            if nr == 1:
                cabecalho = {x: normalizar(y) for x, y in dados.items()}
            elif nr > 1 and dados:
                total += 1
                codigo_remessa = texto(dados.get("B"))
                unidade = texto(dados.get("U"))
                data_ok = _excel_ou_texto_para_datetime(dados.get("A")) is not None
                o_ok = aging_sem_mov(dados.get("O")) is not None
                m_ok = _excel_ou_texto_para_datetime(dados.get("M")) is not None
                if len(codigo_remessa) >= 8 and unidade and data_ok and (o_ok or m_ok):
                    completas += 1
            row.clear()
            while row.getprevious() is not None:
                del row.getparent()[0]
            if nr >= max_linhas + 1:
                break
    return cabecalho, completas, total


def _checar_cabecalhos_sem_mov(cab, arquivo, aba):
    a = cab.get("A", "")
    b = cab.get("B", "")
    u = cab.get("U", "")
    o = cab.get("O", "")
    # O e a coluna Aging nos exports atuais; pode ter cabecalho livre.
    if (
        "data" not in a or "remessa" not in b
        or not ("respons" in u and ("unid" in u or "base" in u))
    ):
        raise ValueError(
            f"{arquivo}: {aba} nao corresponde ao layout SEM MOV corrigido. "
            f"Esperado A=Data, B=Numero da Remessa, U=Unidade Responsavel; "
            f"encontrado A={a!r}, B={b!r}, U={u!r}. "
            "NUNCA usar I/J ou C como alternativa."
        )
    if o and not any(x in o for x in ("dia", "aging", "sem mov", "parad", "tempo")):
        # Aceita um titulo arbitrario da coluna O; quem valida
        # o conteudo real e a leitura amostral e o parse do aging.
        print(f"  INFO {arquivo}: coluna O personalizada: {o!r}", flush=True)


def localizar_layout_sem_mov(path: Path) -> tuple[str, int, dict[str, str]]:
    """Escolhe aba de detalhe com A/B/K/M/O/U; nunca usa C/I/J/N."""
    candidatos = []
    erros = []
    with zipfile.ZipFile(path) as z:
        strings = _shared_strings(z)
        for aba in _sheet_paths(z):
            cab, completas, total = _ler_amostra_sem_mov(z, aba, strings)
            try:
                _checar_cabecalhos_sem_mov(cab, path.name, aba)
            except ValueError as exc:
                erros.append(str(exc))
                continue
            if total and completas >= max(1, int(total * 0.1)):
                candidatos.append((completas, z.getinfo(aba).file_size, aba))
    if not candidatos:
        raise ValueError(
            f"{path.name}: nao encontrei aba com layout A/B/K/M/O/U. "
            "Verifique se O e U existem e se a coluna U se chama Unidade Responsavel. "
            + " | ".join(erros[:3])
        )
    _, _, aba = max(candidatos)
    return aba, 1, dict(SEM_MOV_COLUNAS)


def resolver_unidade_sem_mov(valor, gestao):
    """PROCV estrito por codigo ou nome da Unidade Responsavel (coluna U).

    Codigo/nome inexistente ou ambiguo nao recebe S/C inventado.
    Nunca se utiliza codigo/nome da base mais recente (I/J).
    """
    raw = texto(valor)
    if not raw:
        return "", ""
    codigo = norm_codigo(raw)
    if codigo in gestao:
        return codigo, texto(gestao[codigo].get("base_nome_gestao")) or raw

    # Unidade pode vir como '961417 - PMW 005-TO'.
    encontrados = {
        c for c in re.findall(r"(?<!\d)\d{5,8}(?!\d)", raw) if c in gestao
    }
    if len(encontrados) == 1:
        cod = next(iter(encontrados))
        return cod, texto(gestao[cod].get("base_nome_gestao")) or raw
    if len(encontrados) > 1:
        raise ValueError(f"Unidade Responsavel ambigua na coluna U: {raw!r}")

    # Outra forma do JMS: somente nome da unidade, sem codigo numerico.
    nome = normalizar(raw)
    candidatos = {
        cod for cod, g in gestao.items()
        if nome and normalizar(g.get("base_nome_gestao")) == nome
    }
    if len(candidatos) == 1:
        cod = next(iter(candidatos))
        return cod, texto(gestao[cod].get("base_nome_gestao")) or raw
    if len(candidatos) > 1:
        raise ValueError(
            f"Unidade Responsavel com nome duplicado na Gestao: {raw!r}. "
            "Corrija a gestao para evitar atribuir ao S/C errado."
        )
    # Fora da Gestao: nao infere responsabilidade a partir de I/J.
    # O valor original U fica no nome para auditoria.
    return "", raw


def _data_br_sem_mov(valor):
    """Datas da coluna M: Excel serial, ISO ou texto brasileiro DD/MM/AAAA."""
    s = texto(valor)
    if not s:
        return None
    for fmt in ("%d/%m/%Y", "%d/%m/%Y %H:%M:%S", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    dt = _excel_ou_texto_para_datetime(valor)
    return dt.date() if dt is not None else None

def mapear_abas_sem_mov(path: Path) -> dict[str, list[str]]:
    """Descobre datas operacionais em TODAS as linhas de TODAS as worksheets.

    Um mesmo sheet do JMS pode cruzar a meia-noite entre 27/11 e 28/11.
    A data da primeira linha nao representa a data de toda a aba.
    Resultados sao armazenados apenas durante esta execucao e vinculados ao
    tamanho/mtime do arquivo, para nao repetir a leitura de milhoes de linhas.
    """
    path = path.resolve()
    st = path.stat()
    return _mapear_abas_sem_mov_cache(path, st.st_size, st.st_mtime_ns)


@lru_cache(maxsize=16)
def _mapear_abas_sem_mov_cache(
    path: Path, tamanho: int, modificado_ns: int
) -> dict[str, list[str]]:
    _ = (tamanho, modificado_ns)
    principal, cab_linha, mapa = localizar_layout_sem_mov(path)

    colunas_criticas = {
        mapa.get(campo, "") for campo in
        ("remessa", "ultima_movimentacao", "unidade_responsavel", "aging_label")
    }
    colunas_criticas.discard("")
    colunas_criticas.add("A")
    if len(colunas_criticas) < 5:
        raise ValueError(f"{path.name}: layout sem colunas confiaveis para Sem Mov.")

    nomes_data = {"data", "data de referencia", "data do relatorio",
                  "data da consulta", "data operacional", "data do snapshot"}
    exportacao = data_exportacao_nome(path)
    referencia = None
    por_dia: dict[str, list[str]] = {}
    totais: dict[str, int] = {}

    with zipfile.ZipFile(path) as z:
        abas = _sheet_paths(z)
        if not abas:
            raise ValueError(f"{path.name}: nao ha worksheets no XLSX.")
        strings = _shared_strings(z)

        for aba in abas:
            cabecalho = None
            linhas_aba = 0
            with z.open(aba) as f:
                for _, row in etree.iterparse(
                    f, events=("end",), tag=NS + "row"
                ):
                    numero_linha = int(row.get("r") or 0)
                    valores = {}
                    for cell in row.findall(NS + "c"):
                        col = _col(cell.get("r", ""))
                        if col in colunas_criticas:
                            valores[col] = _valor_cell(cell, strings)

                    if numero_linha == cab_linha:
                        cabecalho = {
                            col: normalizar(valores.get(col, ""))
                            for col in colunas_criticas
                        }
                        if cabecalho.get("A") not in nomes_data:
                            raise ValueError(
                                f"{path.name}: {aba} sem Data do relatorio na "
                                "coluna A. Layout antigo bloqueado."
                            )
                        _checar_cabecalhos_sem_mov(
                            cabecalho, path.name, aba
                        )
                        if referencia is None:
                            referencia = cabecalho
                        elif cabecalho != referencia:
                            raise ValueError(
                                f"{path.name}: cabecalhos divergentes em {aba}."
                            )

                    elif numero_linha > cab_linha:
                        if not valores:
                            row.clear()
                            while row.getprevious() is not None:
                                del row.getparent()[0]
                            continue
                        # Nao contar uma linha vazia formatada como pacote.
                        if not any(texto(v) for v in valores.values()):
                            row.clear()
                            while row.getprevious() is not None:
                                del row.getparent()[0]
                            continue
                        instante = _excel_ou_texto_para_datetime(
                            valores.get("A", "")
                        )
                        if instante is None:
                            raise ValueError(
                                f"{path.name}: {aba}, linha {numero_linha}, "
                                f"Data invalida: {valores.get('A', '')!r}."
                            )
                        dia = instante.date()
                        if exportacao is not None and dia > exportacao:
                            raise ValueError(
                                f"{path.name}: data {dia} na linha "
                                f"{numero_linha} de {aba} posterior a "
                                f"exportacao de {exportacao}."
                            )
                        chave = dia.isoformat()
                        destinos = por_dia.setdefault(chave, [])
                        if aba not in destinos:
                            destinos.append(aba)
                        totais[chave] = totais.get(chave, 0) + 1
                        linhas_aba += 1

                    row.clear()
                    while row.getprevious() is not None:
                        del row.getparent()[0]

            if not cabecalho or not linhas_aba:
                raise ValueError(
                    f"{path.name}: {aba} sem cabecalho ou linhas de Sem Mov."
                )

    explicita = data_explicita_do_nome(path)
    if explicita is not None and set(por_dia) != {explicita.isoformat()}:
        raise ValueError(
            f"{path.name}: data do nome {explicita} difere das datas "
            "encontradas nas linhas das worksheets."
        )

    print(
        f"    Sem Mov MULTIABAS: {path.name} | " +
        ", ".join(
            f"{dia}: {totais[dia]:,} linha(s) em {len(por_dia[dia])} aba(s)"
            for dia in sorted(por_dia)
        ),
        flush=True,
    )
    return por_dia


def iter_sem_mov_layout(
    path: Path, data_ref: Optional[date] = None
) -> Iterator[dict]:
    """Le todos os registros do dia, filtrando pela data de CADA LINHA."""
    sheet, header_row, mapa = localizar_layout_sem_mov(path)
    por_dia = mapear_abas_sem_mov(path)
    if data_ref is None and len(por_dia) != 1:
        raise ValueError(
            f"{path.name}: arquivo com varias datas de Sem Mov. "
            "Informe data_ref ou use importar_tres_auto."
        )
    dia = data_ref.isoformat() if data_ref else next(iter(por_dia))
    if dia not in por_dia:
        raise ValueError(
            f"{path.name}: nao possui dados de Sem Mov para {dia}."
        )
    selecionadas = por_dia[dia]
    mapa = dict(mapa)
    mapa["data_operacional"] = "A"
    colunas = set(mapa.values())
    with zipfile.ZipFile(path) as z:
        strings = _shared_strings(z)
        for aba in selecionadas:
            with z.open(aba) as f:
                for _, row in etree.iterparse(
                    f, events=("end",), tag=NS + "row"
                ):
                    numero_linha = int(row.get("r") or 0)
                    if numero_linha <= header_row:
                        row.clear()
                        continue

                    por_col = {}
                    for cell in row.findall(NS + "c"):
                        col = _col(cell.get("r", ""))
                        if col in colunas:
                            por_col[col] = _valor_cell(cell, strings)
                    if por_col and any(texto(v) for v in por_col.values()):
                        valor_data = por_col.get("A", "")
                        instante = _excel_ou_texto_para_datetime(valor_data)
                        if instante is None:
                            raise ValueError(
                                f"{path.name}: {aba}, linha {numero_linha}, "
                                f"Data invalida {valor_data!r}."
                            )
                        if instante.date().isoformat() == dia:
                            yield {
                                campo: por_col.get(col, "")
                                for campo, col in mapa.items()
                            }

                    row.clear()
                    while row.getprevious() is not None:
                        del row.getparent()[0]



# RETIDOS JMS 2026: A e a remessa; B NAO e a quantidade.
# N e a DATA PREVISTA (base de calculo dos dias em atraso).
# U e V sao niveis separados de problemas, preservados em motivo.
RETIDOS_COLUNAS = {
    "remessa": "A",
    "base_nome": "C",
    "base_codigo": "D",
    "data_prevista_entrega": "N",
    "motivo_1": "U",
    "motivo_2": "V",
}
RETIDOS_CABECALHOS = {
    "A": "numero da remessa",
    "C": "nome da base de entrega",
    "D": "codigo da base de entrega",
    "N": "data prevista de entrega",
    "U": "tipos de problemas de primeiro nivel",
    "V": "tipos de problemas de segundo nivel",
}
RETIDOS_HORARIOS = {
    "horario_coleta": {"horario de coleta"},
    "horario_expedicao": {"horario de expedicao do sc"},
    "horario_recebimento": {"horario de recebimento na base"},
    "horario_saida": {"horario de saida para entrega"},
    "horario_entrega": {"horario da entrega"},
    "data_devolucao": {"data de devolucao"},
}


def localizar_layout_retidos(path: Path) -> tuple[str, int, dict[str, str]]:
    """Verifica obrigatoriamente A/C/D/N/U/V; nao usa B nem X."""
    candidatos = []
    with zipfile.ZipFile(path) as z:
        strings = _shared_strings(z)
        for sheet in _sheet_paths(z):
            with z.open(sheet) as f:
                for _, row in etree.iterparse(f, events=("end",), tag=NS + "row"):
                    nr = int(row.get("r") or 0)
                    if nr > 15:
                        row.clear()
                        break
                    colunas = {}
                    for cell in row.findall(NS + "c"):
                        col = _col(cell.get("r", ""))
                        valor = normalizar(_valor_cell(cell, strings))
                        if col and valor:
                            colunas[col] = valor
                    if all(
                        colunas.get(col) == esperado
                        for col, esperado in RETIDOS_CABECALHOS.items()
                    ):
                        mapa = dict(RETIDOS_COLUNAS)
                        for campo, aliases in RETIDOS_HORARIOS.items():
                            for coluna, cab in colunas.items():
                                if cab in aliases:
                                    mapa[campo] = coluna
                                    break
                        candidatos.append((z.getinfo(sheet).file_size, sheet, nr, mapa))
                        row.clear()
                        break
                    row.clear()
                    while row.getprevious() is not None:
                        del row.getparent()[0]
    if not candidatos:
        raise ValueError(
            f"{path.name}: layout RETIDOS invalido. "
            "Esperado A=Remessa, C=Nome Base, D=Codigo Base, "
            "N=Data Prevista, U=Problema nivel 1, V=Problema nivel 2. "
            "Colunas B (Pedidos) e X (Tempo de retencao) NAO sao usadas."
        )
    _, sheet, nr, mapa = max(candidatos)
    return sheet, nr, mapa


def _data_prevista_retidos(valor):
    """N pode ser serial de data/hora Excel, texto ISO ou DD/MM/AAAA."""
    bruto = texto(valor)
    if not bruto:
        return None
    for fmt in ("%d/%m/%Y", "%d/%m/%Y %H:%M:%S",
                "%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(bruto, fmt).date()
        except ValueError:
            pass
    dt = _excel_ou_texto_para_datetime(valor)
    return dt.date() if dt is not None else None


def _indice_nomes_gestao(gestao):
    indice = {}
    for codigo, item in gestao.items():
        nome = normalizar(item.get("base_nome_gestao"))
        if nome:
            indice.setdefault(nome, set()).add(codigo)
    return indice


def resolver_base_retidos(codigo_original, nome_original, gestao, indice):
    """PROCV D e conferencia C; nunca adivinha S/C ou usa dados da fonte."""
    codigo = norm_codigo(codigo_original)
    nome = texto(nome_original)
    encontrados_nome = indice.get(normalizar(nome), set())
    if codigo and codigo in gestao:
        if encontrados_nome and codigo not in encontrados_nome:
            raise ValueError(
                f"RETIDOS: C ({nome}) aponta outra base que D ({codigo}). "
                "Nao atribuir um S/C incorreto."
            )
        return codigo, nome or texto(gestao[codigo].get("base_nome_gestao"))
    if codigo:
        # Base nacional fora da Gestao; nao usar nome C para anular um D
        # explicito. O dashboard usa apenas bases publicadas do Orlean.
        return codigo, nome
    if len(encontrados_nome) == 1:
        correto = next(iter(encontrados_nome))
        return correto, texto(gestao[correto].get("base_nome_gestao")) or nome
    if len(encontrados_nome) > 1:
        raise ValueError(
            f"RETIDOS: nome C duplicado na Gestao: {nome!r}. "
            "Corrigir o cadastro antes de importar."
        )
    return "", nome


def iter_retidos_layout(path: Path) -> Iterator[dict]:
    sheet, header_row, mapa = localizar_layout_retidos(path)
    colunas = set(mapa.values())

    with zipfile.ZipFile(path) as z:
        strings = _shared_strings(z)
        with z.open(sheet) as f:
            context = etree.iterparse(f, events=("end",), tag=NS + "row")
            for _, row in context:
                numero_linha = int(row.get("r") or 0)
                if numero_linha <= header_row:
                    row.clear()
                    continue

                por_col: dict[str, str] = {}
                for cell in row.findall(NS + "c"):
                    col = _col(cell.get("r", ""))
                    if col in colunas:
                        por_col[col] = _valor_cell(cell, strings)

                if por_col:
                    yield {campo: por_col.get(col, "") for campo, col in mapa.items()}

                row.clear()
                while row.getprevious() is not None:
                    del row.getparent()[0]


def _excel_ou_texto_para_datetime(v) -> Optional[datetime]:
    s = texto(v)
    if not s:
        return None
    try:
        numero = float(s)
        if 20000 <= numero <= 80000:
            dt = from_excel(numero)
            return dt if isinstance(dt, datetime) else datetime.combine(dt, datetime.min.time())
    except (ValueError, TypeError, OverflowError):
        pass

    dt = pd.to_datetime(s, errors="coerce", dayfirst=False)
    if pd.isna(dt):
        return None
    return dt.to_pydatetime()


def inferir_data_retidos(path: Path) -> date:
    """Infere o dia operacional em exports genéricos sem data lógica no nome.

    O export da J&T pode ter nome ...20261102160606.xlsx mesmo contendo o
    snapshot de 30/10, 31/10 ou 01/11. Para esses casos usamos o maior horário
    operacional REAL existente no arquivo (não a data prevista de entrega).
    """
    campos_horario = {
        "horario_coleta", "horario_expedicao", "horario_recebimento",
        "horario_saida", "horario_entrega", "data_devolucao",
    }
    maior: Optional[datetime] = None
    for row in iter_retidos_layout(path):
        for campo in campos_horario:
            dt = _excel_ou_texto_para_datetime(row.get(campo))
            if dt is not None and (maior is None or dt > maior):
                maior = dt

    if maior is None:
        raise ValueError(
            f"{path.name}: não consegui inferir a data operacional pelo conteúdo. "
            "Renomeie para algo como retido_2026-11-01.xlsx."
        )
    return maior.date()



def inferir_data_sem_mov_coluna_a(path: Path) -> Optional[date]:
    """Lê a data de referência da coluna A quando seu cabeçalho for Data.

    Não usa a data de exportação nem a data da última movimentação.
    Confere o início do arquivo rapidamente e cruza com a data do nome.
    Na leitura dos registros, também verifica a data linha a linha.
    """
    sheet, linha_cabecalho, _ = localizar_layout_sem_mov(path)
    nomes_confiaveis = {"data", "data de referencia", "data do relatorio",
                        "data da consulta", "data operacional", "data do snapshot"}
    data_encontrada: Optional[date] = None
    total_linhas = 0
    with zipfile.ZipFile(path) as z:
        strings = _shared_strings(z)
        with z.open(sheet) as f:
            context = etree.iterparse(f, events=("end",), tag=NS + "row")
            for _, row in context:
                numero_linha = int(row.get("r") or 0)
                if numero_linha < linha_cabecalho:
                    row.clear()
                    continue
                cells = row.findall(NS + "c")
                celula_a = next((c for c in cells if _col(c.get("r", "")) == "A"), None)
                valor = _valor_cell(celula_a, strings) if celula_a is not None else ""

                if numero_linha == linha_cabecalho:
                    if normalizar(valor) not in nomes_confiaveis:
                        return None
                elif cells:
                    if total_linhas >= 300:
                        row.clear()
                        break
                    if not texto(valor):
                        raise ValueError(
                            f"{path.name}: coluna A (Data) vazia na linha {numero_linha}."
                        )
                    data_dt = _excel_ou_texto_para_datetime(valor)
                    if data_dt is None:
                        raise ValueError(
                            f"{path.name}: data da coluna A inválida na linha {numero_linha}: {valor!r}"
                        )
                    dia = data_dt.date()
                    if data_encontrada is not None and dia != data_encontrada:
                        raise ValueError(
                            f"{path.name}: coluna A contém mais de um dia "
                            f"({data_encontrada} e {dia}, linha {numero_linha}). "
                            "Não é possível atribuir uma única data ao arquivo."
                        )
                    data_encontrada = dia
                    total_linhas += 1
                row.clear()
                while row.getprevious() is not None:
                    del row.getparent()[0]

    if total_linhas == 0:
        raise ValueError(f"{path.name}: cabeçalho Data encontrado, mas nenhuma linha válida.")
    if data_encontrada is None:
        return None
    print(f"    Sem Mov: data conferida na coluna A: {data_encontrada} "
          f"({total_linhas:,} linhas) | {path.name}")
    return data_encontrada


def data_referencia(path: Path, indicador: str, data_forcada: Optional[date] = None) -> date:
    """Descobre data operacional sem confundir com timestamp da exportação.

    Para Sem Mov, a coluna A 'Data' é a principal evidência.
    Para Retidos, usa a última movimentação efetiva quando não há data lógica.
    --data-ref pode fixar a data do snapshot, respeitando essas evidências.
    """
    explicita = data_explicita_do_nome(path)
    exportacao = data_exportacao_nome(path)
    if exportacao is not None and data_forcada is not None and data_forcada > exportacao:
        raise ValueError(
            f"{path.name}: data de referência {data_forcada} é posterior "
            f"à exportação de {exportacao}; confira o arquivo."
        )
    if indicador == "sem_mov":
        # Uma renomeação manual pode indicar um dia diferente do snapshot real.
        # Quando a coluna A é 'Data', sua referência deve concordar com o nome.
        data_da_coluna = inferir_data_sem_mov_coluna_a(path)
        if explicita is not None and data_da_coluna is not None and explicita != data_da_coluna:
            raise ValueError(
                f"DATA DIVERGENTE em {path.name}: nome indica {explicita}, "
                f"mas a coluna A contém {data_da_coluna}. "
                "Renomeie de acordo com a data operacional real; importação bloqueada."
            )
        if data_forcada is not None:
            if data_da_coluna is not None and data_forcada != data_da_coluna:
                raise ValueError(
                    f"DATA DIVERGENTE em {path.name}: --data-ref indica "
                    f"{data_forcada}, mas a coluna A indica {data_da_coluna}."
                )
            if explicita is not None and data_forcada != explicita:
                raise ValueError(
                    f"DATA DIVERGENTE em {path.name}: --data-ref indica "
                    f"{data_forcada}, mas o nome indica {explicita}."
                )
            return data_forcada
        if data_da_coluna is not None:
            resultado = data_da_coluna
        elif explicita is not None:
            resultado = explicita
        else:
            raise ValueError(
                f"{path.name}: sem data confiável de snapshot na coluna A. "
                "Use --data-ref AAAA-MM-DD somente após confirmar a data operacional."
            )
        if exportacao is not None and resultado > exportacao:
            raise ValueError(
                f"DATA DIVERGENTE em {path.name}: data operacional {resultado} "
                f"é posterior à exportação de {exportacao}."
            )
        return resultado
    if indicador == "retidos":
        if explicita is not None:
            if data_forcada is not None and data_forcada != explicita:
                raise ValueError(
                    f"DATA DIVERGENTE em {path.name}: --data-ref indica "
                    f"{data_forcada}, mas o nome indica {explicita}."
                )
            return explicita
        try:
            ultima_operacao = inferir_data_retidos(path)
        except ValueError:
            if data_forcada is None:
                raise
            print(
                f"    Retidos: data informada por --data-ref: {data_forcada} "
                f"| não foi possível inferir pelos horários | {path.name}"
            )
            return data_forcada
        if exportacao is not None and ultima_operacao > exportacao:
            raise ValueError(
                f"DATA DIVERGENTE em {path.name}: última operação "
                f"{ultima_operacao} é posterior à exportação {exportacao}."
            )
        if data_forcada is not None:
            if ultima_operacao > data_forcada:
                raise ValueError(
                    f"DATA DIVERGENTE em {path.name}: --data-ref indica "
                    f"{data_forcada}, mas a última operação identificada "
                    f"é de {ultima_operacao}."
                )
            print(
                f"    Retidos: data de referência informada: {data_forcada} "
                f"| última operação: {ultima_operacao} | {path.name}"
            )
            return data_forcada
        print(
            f"    Retidos: data INFERIDA pela última operação: {ultima_operacao} "
            f"| exportação: {exportacao or 'não identificada'} | {path.name}. "
            "Confirme a data no --dry-run antes de importar."
        )
        return ultima_operacao
    raise ValueError(f"Indicador não reconhecido: {indicador}")


# -----------------------------------------------------------------------------
# Transformação
# -----------------------------------------------------------------------------

def detectar_indicador(path: Path) -> str:
    nome = normalizar(path.stem)

    # Nomes originais das duas exportações J&T: não precisam ser renomeados.
    if nome.startswith("monitoramento de movimentacao em tempo real"):
        return "sem_mov"
    if nome.startswith("estatistica de itens retidos na base"):
        return "retidos"

    # Compatibilidade com as exportações históricas renomeadas.
    if any(x in nome for x in ("retido", "retencao")):
        return "retidos"
    if any(x in nome for x in ("sem mov", "sem_mov", "movimentacao")):
        return "sem_mov"

    # Depois usa apenas os pais próximos/estruturados. Não olha todos os ancestrais,
    # pois o nome do projeto contém "sem_mov_retido" e causaria falso positivo.
    pais_proximos = [normalizar(path.parent.name), normalizar(path.parent.parent.name)]
    if _eh_subpath(path, RET_DIR) or any("retido" in p for p in pais_proximos):
        return "retidos"
    if _eh_subpath(path, SEM_DIR) or any("sem_mov" in p or "sem mov" in p for p in pais_proximos):
        return "sem_mov"

    # So identifica Sem Mov desconhecido se o layout NOVO A/B/K/M/O/U
    # estiver presente; jamais usa Aging antigo da coluna O.
    try:
        localizar_layout_sem_mov(path)
        return "sem_mov"
    except ValueError:
        pass
    raise ValueError(f"Não consegui identificar se o arquivo é SEM MOV ou RETIDOS: {path.name}")


def sem_mov_records(path: Path, gestao: Dict[str, dict], data_ref: date) -> Iterator[dict]:
    """A/B/K/M/O/U: remessa B vale uma unidade, base/gestor somente pela U.

    - A: data operacional do snapshot
    - B: remessa, nunca quantidade da coluna C
    - K: tipo da ultima operacao
    - M: data da ultima movimentacao, usada para conferir N
    - O: Aging em dias sem movimento, fonte prioritaria
    - U: unidade responsavel, PROCV na Gestao Orlean
    """
    unidades_cache = {}
    for r in iter_sem_mov_layout(path, data_ref):
        remessa = texto(r.get("remessa"))
        if not remessa or len(remessa) < 8:
            raise ValueError(
                f"{path.name}: numero da remessa invalido na coluna B: {remessa!r}."
            )
        data_linha = texto(r.get("data_operacional"))
        dt_linha = _data_br_sem_mov(data_linha)
        if dt_linha != data_ref:
            raise ValueError(
                f"{path.name}: Data da coluna A para {remessa}: "
                f"{data_linha!r}; esperado {data_ref}."
            )
        dt_mov = _data_br_sem_mov(r.get("ultima_movimentacao"))
        if dt_mov is not None and dt_mov > data_ref:
            raise ValueError(
                f"{path.name}: remessa {remessa} com movimentacao da coluna M "
                f"posterior a data do relatorio ({dt_mov} > {data_ref})."
            )
        # O Aging está na coluna O nos exports atuais. Se a fórmula não tiver valor em cache no XLSX,
        # permite derivar A-M explicitamente; nao usa o aging antigo da O.
        n_original = texto(r.get("aging_label"))
        if n_original:
            aging = aging_sem_mov(n_original)
            if aging is None:
                raise ValueError(
                    f"{path.name}: Aging N invalido para {remessa}: {n_original!r}."
                )
        elif dt_mov is not None:
            aging = (data_ref - dt_mov).days
        else:
            raise ValueError(
                f"{path.name}: remessa {remessa} sem dias na coluna O "
                "e sem data valida em M. Cole N como valores antes de importar."
            )
        if not 0 <= aging <= 3650:
            raise ValueError(
                f"{path.name}: Aging O fora do intervalo para {remessa}: {aging}."
            )
        unidade = texto(r.get("unidade_responsavel"))
        if not unidade:
            raise ValueError(
                f"{path.name}: remessa {remessa} sem Unidade Responsavel U."
            )
        if unidade not in unidades_cache:
            unidades_cache[unidade] = resolver_unidade_sem_mov(unidade, gestao)
        codigo, nome_base = unidades_cache[unidade]
        g = gestao.get(codigo, {})
        yield {
            "indicador": "sem_mov",
            "data": data_ref.isoformat(),
            "remessa": remessa,
            "pedidos": 1,  # COUNT remessa B por dia, nunca soma de C
            "base_codigo": codigo,
            "base_nome": nome_base,
            "aging_label": f"{aging} dias",
            "aging_valor": aging,
            "acima_3": int(aging >= 4),
            "acima_10": int(aging > 10),
            "uf": g.get("uf", ""),
            "rm": g.get("rm", ""),
            "sc": g.get("sc", ""),
            "regional": g.get("regional", ""),
            "motivo": texto(r.get("motivo_1")), # K: ultima operacao
            "arquivo": path.name,
        }


def retidos_records(path: Path, gestao: Dict[str, dict], data_ref: date) -> Iterator[dict]:
    """RETIDOS: remessa A vale um pacote, D/C definem base, N define atraso.

    NAO usa B=Pedidos nem X=Tempo de retencao. Aging e o numero
    de dias APOS a Data Prevista de Entrega N no snapshot data_ref.
    A data N posterior a data_ref representa atraso zero.
    """
    indice_nomes = _indice_nomes_gestao(gestao)
    for r in iter_retidos_layout(path):
        remessa = texto(r.get("remessa"))
        if len(remessa) < 8 or not any(ch.isdigit() for ch in remessa):
            raise ValueError(
                f"{path.name}: remessa A invalida: {remessa!r}."
            )
        prevista = _data_prevista_retidos(r.get("data_prevista_entrega"))
        if prevista is None:
            raise ValueError(
                f"{path.name}: remessa {remessa} sem Data Prevista valida "
                f"na coluna N: {r.get('data_prevista_entrega')!r}."
            )
        aging = max(0, (data_ref - prevista).days)
        if aging > 3650:
            raise ValueError(
                f"{path.name}: dias apos prazo suspeitos para {remessa}: {aging}."
            )
        codigo, nome = resolver_base_retidos(
            r.get("base_codigo"), r.get("base_nome"),
            gestao, indice_nomes,
        )
        g = gestao.get(codigo, {})
        p1 = texto(r.get("motivo_1"))
        p2 = texto(r.get("motivo_2"))
        motivo = " | ".join(
            x for x in (
                f"Nivel 1: {p1}" if p1 else "",
                f"Nivel 2: {p2}" if p2 else "",
            ) if x
        )
        yield {
            "indicador": "retidos",
            "data": data_ref.isoformat(),
            "remessa": remessa,
            "pedidos": 1, # Contagem da remessa A, nunca da coluna B
            "base_codigo": codigo,
            "base_nome": nome,
            "aging_label": f"{aging} dias apos prazo (prevista {prevista.isoformat()})",
            "aging_valor": aging,
            "acima_3": int(aging >= 4),
            "acima_10": int(aging > 10),
            "uf": g.get("uf", ""),
            "rm": g.get("rm", ""),
            "sc": g.get("sc", ""),  # S/C somente da Gestao do Orlean
            "regional": g.get("regional", ""),
            "motivo": motivo,
            "arquivo": path.name,
        }


def registro_chave(rec: dict) -> str:
    remessa = texto(rec.get("remessa"))
    if remessa:
        base = "|".join((rec["indicador"], rec["data"], remessa, texto(rec.get("base_codigo"))))
    else:
        campos = (
            "indicador", "data", "pedidos", "base_codigo", "base_nome", "aging_label",
            "aging_valor", "acima_3", "acima_10", "uf", "rm", "sc", "regional", "motivo",
        )
        base = "|".join(texto(rec.get(c)) for c in campos)
    return hashlib.sha256(base.encode("utf-8")).hexdigest()


# -----------------------------------------------------------------------------
# API
# -----------------------------------------------------------------------------

def _headers() -> dict[str, str]:
    # Evita respostas comprimidas em Zstandard no JT074, que tem pouca memoria
    # disponivel e ja apresentou ContentDecodingError por falta de RAM.
    h = {"Content-Type": "application/json", "Accept-Encoding": "identity"}
    if API_KEY:
        h["X-API-Key"] = API_KEY
    return h


def testar_api(session: requests.Session) -> None:
    """Valida URL e X-API-Key antes de começar a ler arquivos grandes."""
    if not API_KEY:
        raise RuntimeError(
            "JT_API_KEY não foi carregada. Crie/ajuste o arquivo .env na mesma pasta "
            "do importar_excel.py e defina JT_API_KEY com a mesma chave configurada na JT API."
        )

    resp = session.post(
        f"{API_URL}/query",
        headers=_headers(),
        json={"sql": "SELECT 1 AS ok", "params": []},
        timeout=min(API_TIMEOUT, 30),
    )
    if resp.status_code == 401:
        raise RuntimeError(
            "JT API recusou a autenticação (HTTP 401). O valor de JT_API_KEY no .env "
            "deste indicador não é o mesmo valor configurado no servidor da JT API."
        )
    if not resp.ok:
        raise RuntimeError(f"Falha ao testar JT API: HTTP {resp.status_code}: {resp.text[:1000]}")


def enviar_lote(session: requests.Session, registros: list[dict]) -> None:
    """Importacao idempotente com retry limitado para falhas transitorias.

    Cloudflare 502/503/504 ou ReadTimeout podem ocorrer DEPOIS de o lote
    ter sido gravado no servidor. A chave do upsert garante que reenviar o
    MESMO lote nao incrementa a contagem de remessas no PostgreSQL.
    Nao repetimos respostas 400/401/403, pois sao erros permanentes.
    """
    if not registros:
        return
    payload = {
        "tabela": "sem_mov_retidos_detalhe",
        "chave": ["indicador", "data", "remessa", "base_codigo"],
        "registros": registros,
        "criar_tabela": False,
        "adicionar_colunas": False,
    }
    tentativas = max(1, min(int(os.getenv("JT_IMPORT_RETRIES", "5")), 8))
    codigos_transitorios = {429, 502, 503, 504, 520, 522, 524}
    for tentativa in range(1, tentativas + 1):
        try:
            resp = session.post(
                f"{API_URL}/import",
                headers=_headers(),
                json=payload,
                timeout=API_TIMEOUT,
            )
            if resp.ok:
                return
            if resp.status_code not in codigos_transitorios:
                raise RuntimeError(
                    f"JT API retornou HTTP {resp.status_code}: "
                    f"{resp.text[:700]}"
                )
            motivo = f"HTTP {resp.status_code}"
        except (
            requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
        ) as exc:
            motivo = f"{type(exc).__name__}: {str(exc)[:200]}"
        if tentativa == tentativas:
            raise RuntimeError(
                f"JT API indisponivel apos {tentativas} tentativa(s) "
                f"de envio do mesmo lote ({len(registros)} remessas). "
                f"Ultima falha: {motivo}. "
                "Os lotes anteriores permanecem gravados; "
                "repetir a carga usa UPSERT e nao duplica remessas."
            )
        pausa = min(2 ** tentativa, 20)
        print(
            f"  JT API instavel ({motivo}). Tentativa "
            f"{tentativa}/{tentativas}; reenvio idempotente "
            f"do lote em {pausa}s...",
            flush=True,
        )
        time.sleep(pausa)


def verificar_layout_sem_mov_atual(path: Path) -> tuple[bool, str]:
    try:
        sheet, _, mapa = localizar_layout_sem_mov(path)
    except ValueError as exc:
        return False, str(exc)
    esperado = (
        mapa.get("data_operacional") == "A"
        and mapa.get("remessa") == "B"
        and mapa.get("motivo_1") == "K"
        and mapa.get("ultima_movimentacao") == "M"
        and mapa.get("aging_label") == "O"
        and mapa.get("unidade_responsavel") == "U"
    )
    return esperado, (
        f"aba={sheet} | A=Data | B=Numero Remessa | K=Ultima Operacao "
        "| M=Data Ultima Movimentacao | O=Aging "
        "| U=Unidade Responsavel (Gestao Orlean)"
    )



def processar_arquivo(
    path: Path,
    indicador: str,
    data_ref: date,
    gestao: Dict[str, dict],
    session: Optional[requests.Session],
    dry_run: bool,
) -> tuple[int, int, int, int]:
    gerador = (
        sem_mov_records(path, gestao, data_ref)
        if indicador == "sem_mov"
        else retidos_records(path, gestao, data_ref)
    )

    lote: dict[str, dict] = {}
    vistos_por_indicador: dict[str, tuple[str, int]] = {}
    linhas = pedidos = enviados = sem_gestao = 0
    proximo_progresso = 10000

    # Segurança: antes de enviar qualquer lote, valida uma amostra do cruzamento
    # com Gestão. Isso detecta layout que apontou a coluna errada como código da base.
    amostra = list(islice(gerador, 3000))
    if not amostra:
        raise ValueError(f"{path.name}: nenhuma linha reconhecida. Confira colunas e Aging.")

    if indicador == "sem_mov":
        if any(not texto(rec.get("remessa")) for rec in amostra):
            raise ValueError(
                f"{path.name}: amostra de Sem Mov com remessa B vazia. "
                "Importação bloqueada."
            )
        sem_match_amostra = sum(1 for rec in amostra if norm_codigo(rec.get("base_codigo")) not in gestao)
        taxa_sem_match = sem_match_amostra / len(amostra)
        if taxa_sem_match >= 0.70:
            estrutura_ok, detalhes = verificar_layout_sem_mov_atual(path)
            if estrutura_ok:
                print(
                    f"  AVISO {path.name}: {taxa_sem_match:.1%} sem Gestão nas "
                    f"primeiras {len(amostra):,} linhas (amostra possivelmente "
                    "ordenada por base). Cabeçalhos da base atual conferidos: "
                    f"{detalhes}",
                    flush=True,
                )
            else:
                exemplos = []
                for rec in amostra:
                    cod = norm_codigo(rec.get("base_codigo"))
                    if cod and cod not in gestao and cod not in exemplos:
                        exemplos.append(cod)
                    if len(exemplos) >= 8:
                        break
                raise ValueError(
                    f"cruzamento com Gestão reprovado: {taxa_sem_match:.1%} "
                    f"na amostra. Layout não confirmado: {detalhes}. "
                    f"Exemplos: {', '.join(exemplos) or '-'}"
                )

    for rec in chain(amostra, gerador):
        if indicador in ("sem_mov", "retidos"):
            numero = texto(rec["remessa"])
            identidade = (norm_codigo(rec.get("base_codigo")), int(rec["aging_valor"]))
            anterior = vistos_por_indicador.get(numero)
            if anterior is not None:
                if anterior != identidade:
                    raise ValueError(
                        f"{path.name}: remessa {numero} repetida no mesmo dia "
                        "com base responsavel ou dias de aging diferentes. "
                        "Nao atribuir a duas bases."
                    )
                continue
            vistos_por_indicador[numero] = identidade
        chave = registro_chave(rec)
        if chave not in lote:
            linhas += 1
            pedidos += int(rec["pedidos"])
            if not rec.get("rm"):
                sem_gestao += 1
        else:
            pedidos += int(rec["pedidos"]) - int(lote[chave]["pedidos"])
        lote[chave] = rec

        if len(lote) >= BATCH_SIZE:
            valores = list(lote.values())
            if not dry_run:
                assert session is not None
                enviar_lote(session, valores)
            enviados += len(valores)
            if not dry_run and enviados >= proximo_progresso:
                print(
                    f"  ENVIO {indicador} {data_ref}: "
                    f"{enviados:,} remessas enviadas em lotes.",
                    flush=True,
                )
                proximo_progresso = enviados + 10000
            lote.clear()

    if lote:
        valores = list(lote.values())
        if not dry_run:
            assert session is not None
            enviar_lote(session, valores)
        enviados += len(valores)

    if linhas == 0:
        raise ValueError(f"{path.name}: nenhuma linha reconhecida. Confira colunas e Aging.")

    return linhas, pedidos, enviados, sem_gestao


# -----------------------------------------------------------------------------
# Localização de XLSX / ZIP
# -----------------------------------------------------------------------------

def _eh_subpath(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def extrair_zip(zip_path: Path) -> list[Path]:
    """Extrai somente XLSX, ignorando caminhos perigosos e arquivos temporários."""
    st = zip_path.stat()
    assinatura = f"{zip_path.resolve()}|{st.st_size}|{st.st_mtime_ns}"
    digest = hashlib.sha1(assinatura.encode("utf-8")).hexdigest()[:10]
    destino = CACHE_ZIP_DIR / f"{zip_path.stem}_{digest}"
    destino.mkdir(parents=True, exist_ok=True)

    saida: list[Path] = []
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            nome = Path(info.filename).name
            if not nome.lower().endswith(".xlsx") or nome.startswith("~$"):
                continue
            alvo = destino / nome
            if not alvo.exists() or alvo.stat().st_size != info.file_size:
                with z.open(info) as src, open(alvo, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            saida.append(alvo)
    return saida


def coletar_candidatos(fontes: list[str]) -> list[Path]:
    candidatos: list[Path] = []

    if fontes:
        bases = [Path(f).expanduser().resolve() for f in fontes]
    else:
        bases = [DADOS_DIR, BASE_DIR]

    for base in bases:
        if not base.exists():
            print(f"  IGNORADO: caminho não existe: {base}")
            continue
        if base.is_dir():
            candidatos.extend(base.rglob("*.xlsx"))
            candidatos.extend(base.rglob("*.zip"))
        elif base.suffix.lower() in {".xlsx", ".zip"}:
            candidatos.append(base)

    # Expande ZIPs. ZIP dentro da própria pasta de cache não será recursivamente reaberto.
    expandidos: list[Path] = []
    vistos: set[Path] = set()
    for p in candidatos:
        p = p.resolve()
        if p in vistos:
            continue
        vistos.add(p)
        if _eh_subpath(p, CACHE_ZIP_DIR):
            continue
        if p.suffix.lower() == ".zip":
            try:
                expandidos.extend(extrair_zip(p))
            except zipfile.BadZipFile:
                print(f"  IGNORADO: ZIP inválido: {p.name}")
        elif p.suffix.lower() == ".xlsx":
            expandidos.append(p)

    return expandidos


def _parece_arquivo_gestao(path: Path) -> bool:
    # Pode existir outra copia da Gestão no diretório raiz ou dentro de ZIP.
    # Alguns ZIPs antigos também podem trazer o nome com mojibake (ex.: Gest├úo).
    # Em todos os casos, "gest...colaboradores" identifica a planilha de apoio.
    nome = path.name.lower().strip()
    return nome.startswith("gest") and "colaboradores" in nome


def localizar_arquivos(
    fontes: list[str],
    gestao_path: Path,
    data_forcada: Optional[date] = None,
    strict_reconhecimento: bool = False,
    data_minima: Optional[date] = None,
) -> list[tuple[Path, str, date]]:
    encontrados: dict[tuple[str, str, str], tuple[Path, str, date]] = {}
    gestao_real = gestao_path.resolve() if gestao_path.exists() else None

    for path in coletar_candidatos(fontes):
        try:
            if gestao_real and path.resolve() == gestao_real:
                continue
            if _parece_arquivo_gestao(path):
                continue
            if path.name.startswith("~$"):
                continue
            # Um arquivo exportado antes do corte nao pode conter um snapshot
            # operacional posterior a esse corte. Evita ler XLSX antigos.
            if data_minima is not None:
                exportado = data_exportacao_nome(path)
                if exportado is not None and exportado < data_minima:
                    continue
            indicador = detectar_indicador(path)
            data_ref = data_referencia(path, indicador, data_forcada=data_forcada)
            if data_minima is not None and data_ref < data_minima:
                continue
            # Mesmo conteúdo pode aparecer solto e dentro de ZIP. Mantém um por nome/data/indicador.
            chave = (indicador, data_ref.isoformat(), path.name.lower())
            encontrados[chave] = (path, indicador, data_ref)
        except Exception as exc:
            if "DATA DIVERGENTE" in str(exc) or strict_reconhecimento:
                # Em modo estrito, problemas de data/layout não são ignorados.
                raise ValueError(f"{path.name}: {exc}") from exc
            print(f"  IGNORADO: {path.name} | {exc}")

    return sorted(encontrados.values(), key=lambda x: (x[2], x[1], x[0].name.lower()))


def imprimir_cobertura(arquivos: list[tuple[Path, str, date]]) -> None:
    for indicador in ("sem_mov", "retidos"):
        datas = sorted({d for _, ind, d in arquivos if ind == indicador})
        if not datas:
            continue
        esperado = {datas[0] + timedelta(days=i) for i in range((datas[-1] - datas[0]).days + 1)}
        faltando = sorted(esperado - set(datas))
        print(f"Cobertura {indicador}: {datas[0]} até {datas[-1]} | {len(datas)} dia(s)")
        if faltando:
            print("  ATENÇÃO - dia(s) sem arquivo: " + ", ".join(d.strftime("%d/%m/%Y") for d in faltando))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Importa múltiplos XLSX/ZIP de Sem Mov e Retidos para a JT API/PostgreSQL."
    )
    parser.add_argument(
        "fontes",
        nargs="*",
        help="Arquivos XLSX/ZIP ou pastas. Sem argumentos, varre dados/ e a pasta do projeto.",
    )
    parser.add_argument(
        "--gestao",
        default=str(GESTAO_PADRAO),
        help="Caminho do Excel Gestão de colaboradores.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Lê, valida e contabiliza tudo sem enviar para a API.",
    )
    parser.add_argument(
        "--check-api",
        action="store_true",
        help="Testa somente URL/chave da JT API e encerra, sem ler planilhas nem importar.",
    )
    parser.add_argument(
        "--data-ref", "--data",
        dest="data_ref",
        metavar="AAAA-MM-DD",
        help="Data operacional confirmada para arquivos de exportação com nome genérico; "
             "não usa o timestamp de download como data do indicador.",
    )
    parser.add_argument(
        "--a-partir-de",
        metavar="AAAA-MM-DD",
        help="Processa somente snapshots desta data em diante; ignora dias antigos "
             "sem apagar ou alterar registros existentes. Use quando os dias "
             "anteriores ja estiverem confirmados no PostgreSQL.",
    )
    parser.add_argument(
        "--lote",
        type=int,
        metavar="N",
        help="Registros por envio à JT API (50 a 3000). Para evitar timeout, use 100 ou 250.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Interrompe no primeiro arquivo com erro. Sem esta opção, registra o erro e continua os demais.",
    )
    return parser.parse_args()



def aplicar_sc_confirmado_no_postgres(session: requests.Session, gestao: Dict[str, dict]) -> None:
    """Preserva correções manuais já publicadas quando o XLSX local está desatualizado.

    O CSV é o plano de correção auditado criado por corrigir_johan_todo_banco.py.
    Só esses códigos recebem o S/C da dimensão já confirmada na JT API.
    O histórico bruto não é atualizado aqui, apenas os novos upserts.
    """
    plano = BASE_DIR / "auditoria_gestao_19a02" / "correcao_johan_11_bases.csv"
    if not plano.is_file():
        return

    with plano.open("r", encoding="utf-8-sig", newline="") as arquivo:
        reader = csv.DictReader(arquivo, delimiter=";")
        if not reader.fieldnames or "base_codigo" not in reader.fieldnames:
            raise RuntimeError(
                f"{plano.name}: falta a coluna base_codigo. "
                "Importação bloqueada para evitar S/C incorreto."
            )
        codigos = sorted({
            norm_codigo(row.get("base_codigo"))
            for row in reader if norm_codigo(row.get("base_codigo"))
        })
    if not codigos:
        raise RuntimeError(f"{plano.name}: lista vazia de bases corrigidas.")

    marcas = ", ".join("%s" for _ in codigos)
    sql = (
        "SELECT base_codigo, sc, rm FROM public.jt_gestao_bases "
        f"WHERE base_codigo IN ({marcas})"
    )
    resp = session.post(
        f"{API_URL}/query",
        headers=_headers(),
        json={"sql": sql, "params": codigos},
        timeout=min(API_TIMEOUT, 60),
    )
    if not resp.ok:
        raise RuntimeError(
            f"Não consegui confirmar os S/C publicados no PostgreSQL: "
            f"HTTP {resp.status_code}: {resp.text[:250]}"
        )
    payload = resp.json()
    if isinstance(payload, dict):
        rows = next(
            (payload.get(k) for k in ("rows", "data", "result", "resultado", "registros")
             if isinstance(payload.get(k), list)), None
        )
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = None
    if rows is None:
        raise RuntimeError("Resposta inválida ao consultar os S/C publicados.")

    publicados = {}
    for row in rows:
        if isinstance(row, dict):
            cod, sc, rm = row.get("base_codigo"), row.get("sc"), row.get("rm")
        elif isinstance(row, (list, tuple)) and len(row) == 3:
            cod, sc, rm = row
        else:
            raise RuntimeError("Formato inválido de linha da Gestão publicada.")
        publicados[norm_codigo(cod)] = {"sc": texto(sc), "rm": texto(rm)}

    ausentes = [codigo for codigo in codigos if codigo not in publicados or codigo not in gestao]
    if ausentes:
        raise RuntimeError(
            "Correção manual não encontrada na dimensão ou no XLSX para "
            + ", ".join(ausentes)
            + ". Importação bloqueada para não reverter S/C."
        )

    atualizados = 0
    for codigo in codigos:
        banco = publicados[codigo]
        if not banco["sc"]:
            raise RuntimeError(
                f"Base {codigo}: S/C vazio na dimensão publicada. "
                "Importação bloqueada para preservar correções anteriores."
            )
        rm_excel = normalizar(gestao[codigo].get("rm"))
        rm_banco = normalizar(banco["rm"])
        if rm_excel and rm_banco and rm_excel != rm_banco:
            raise RuntimeError(
                f"Base {codigo}: R/M do Excel diverge da Gestão publicada. "
                "Conferir antes de importar."
            )
        anterior = texto(gestao[codigo].get("sc"))
        if normalizar(anterior) != normalizar(banco["sc"]):
            gestao[codigo]["sc"] = banco["sc"]
            atualizados += 1
    print(
        f"Gestão confirmada: {len(codigos)} base(s) com correção manual "
        f"protegidas pela dimensão PostgreSQL; {atualizados} S/C "
        "ajustados na memória para esta importação.",
        flush=True,
    )


def main() -> None:
    args = parse_args()
    global BATCH_SIZE
    if args.lote is not None:
        if not (50 <= args.lote <= 3000):
            raise ValueError("--lote precisa ficar entre 50 e 3000.")
        BATCH_SIZE = args.lote
    data_forcada = None
    if args.data_ref:
        try:
            data_forcada = date.fromisoformat(args.data_ref)
        except ValueError as exc:
            raise ValueError(
                "--data-ref exige uma data válida no formato AAAA-MM-DD."
            ) from exc
    data_minima = None
    if args.a_partir_de:
        try:
            data_minima = date.fromisoformat(args.a_partir_de)
        except ValueError as exc:
            raise ValueError(
                "--a-partir-de exige uma data valida no formato AAAA-MM-DD."
            ) from exc
    gestao_path = Path(args.gestao).expanduser().resolve()

    if not API_URL and not args.dry_run:
        raise RuntimeError("Defina JT_API_URL no .env.")

    if args.check_api:
        with requests.Session() as session:
            print(f"Testando JT API: {API_URL}")
            testar_api(session)
            print("JT API: autenticação OK")
        return

    gestao = carregar_gestao(gestao_path)
    print("=" * 88)
    print("IMPORTAÇÃO SEM MOV / RETIDOS - J&T")
    print("=" * 88)
    print(f"Gestão: {gestao_path.name} | {len(gestao):,} códigos únicos")
    print(f"Modo: {'VALIDAÇÃO (sem envio)' if args.dry_run else 'IMPORTAÇÃO'}")
    if not args.dry_run:
        print(f"Destino: {API_URL}/import")

    arquivos = localizar_arquivos(
        args.fontes, gestao_path,
        data_forcada=data_forcada,
        strict_reconhecimento=args.strict,
        data_minima=data_minima,
    )
    if not arquivos:
        print("Nenhum XLSX de SEM MOV/RETIDOS encontrado.")
        return

    print(f"Arquivos reconhecidos: {len(arquivos)}")
    for path, indicador, data_ref in arquivos:
        print(f"  - {data_ref} | {indicador:8s} | {path.name}")
    print("-" * 88)
    imprimir_cobertura(arquivos)
    print("=" * 88)

    total_linhas = total_pedidos = total_enviados = total_sem_gestao = 0
    erros: list[tuple[Path, str]] = []
    session: Optional[requests.Session] = None if args.dry_run else requests.Session()
    try:
        if session is not None:
            print("Testando autenticação da JT API...")
            testar_api(session)
            print("JT API: autenticação OK")
            aplicar_sc_confirmado_no_postgres(session, gestao)
            print("-" * 88)

        for path, indicador, data_ref in arquivos:
            try:
                linhas, pedidos, enviados, sem_gestao = processar_arquivo(
                    path, indicador, data_ref, gestao, session, args.dry_run
                )
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                if args.strict:
                    raise
                erros.append((path, str(exc)))
                print(f"ERRO {indicador:8s} | {data_ref} | {path.name} | {exc}")
                continue

            total_linhas += linhas
            total_pedidos += pedidos
            total_enviados += enviados
            total_sem_gestao += sem_gestao
            sufixo = "validados" if args.dry_run else "upserts"
            print(
                f"  OK {indicador:8s} | {data_ref} | {linhas:,} registros | "
                f"{pedidos:,} pedidos | {sem_gestao:,} sem Gestão | {enviados:,} {sufixo} | {path.name}"
            )
    finally:
        if session is not None:
            session.close()

    print("=" * 88)
    print(f"Registros processados: {total_linhas:,}")
    print(f"Pedidos processados:   {total_pedidos:,}")
    print(f"Linhas sem Gestão:      {total_sem_gestao:,}")
    print(f"{'Registros validados' if args.dry_run else 'Upserts enviados'}: {total_enviados:,}")
    if erros:
        print(f"Arquivos com erro:      {len(erros)}")
        for path, erro in erros:
            print(f"  - {path.name}: {erro}")
        print("Execução concluída com erro(s); os demais arquivos foram processados normalmente.")
    else:
        print("Validação concluída." if args.dry_run else "Importação concluída.")


if __name__ == "__main__":
    main()
