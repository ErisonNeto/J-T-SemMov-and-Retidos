# -*- coding: utf-8 -*-
r"""Importacao NOVA, incremental e isolada de 10 Sem Mov + 10 Retidos.

- Planejamento (sem reler planilhas, sem conectar ao banco):
    python importar_reconstrucao.py --entrada dados --inicio-retidos 2026-11-23
- Aplicacao (somente apos comprovar cada data com evidencia de filtro JMS):
    python importar_reconstrucao.py --entrada dados --inicio-retidos 2026-11-23 --aplicar --manifesto-datas-retidos dados/auditoria_do_zero/homologacao_datas_retidos.csv
- Posteriormente, novos arquivos:
    python importar_reconstrucao.py --entrada dados --filtro "" --novos --inicio-retidos DATA_INICIAL_DA_CARGA --aplicar --manifesto-datas-retidos CAMINHO_MANIFESTO.csv

Nao usa ZIPs, public.sem_mov_retidos_detalhe, jt_outlet ou endpoints Render.
Snapshots RETIDOS: os nomes possuem a DATA DE EXPORTACAO, nao a do
relatorio; a associacao sequencial sugerida EXIGE confirmacao explicita.
A confirmacao sequencial por nome nao habilita mais --aplicar. E obrigatorio
o manifesto CSV com data real + evidencia JMS para cada XLSX de Retidos.
O SQL atual nao reescreve cargas anteriores: divergencias exigem recarga
controlada, para nao mudar historicos silenciosamente.
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter
from datetime import date, timedelta
import getpass
import json
import os
from pathlib import Path
import re
import sys
import zipfile

import psycopg
from psycopg.types.json import Jsonb

from auditar_fontes_novas import (
    compart_strings, eh_cabecalho, fmt_date, linhas_xlsx, tipo,
)

ROOT = Path(__file__).resolve().parent
SQL_FILE = ROOT / "sql" / "estrutura_reconstrucao_v1.sql"
AUDIT = ROOT / "dados" / "auditoria_do_zero" / "cabecalhos_e_auditoria.json"

COLUNAS = {
    "sem_mov": (
        "data", "remessa", "base_codigo", "base_nome",
        "unidade_responsavel", "ultima_operacao", "ultima_movimentacao",
        "aging_dias", "aging_origem", "arquivo_origem", "aba_origem",
        "linha_origem", "dados_originais",
    ),
    "retidos": (
        "data", "remessa", "base_codigo", "base_nome",
        "prevista_entrega", "atraso_dias", "motivo_nivel_1",
        "motivo_nivel_2", "arquivo_origem", "aba_origem",
        "linha_origem", "dados_originais",
    ),
}
# Campos relevantes para uma contagem de PACOTES correta. Nao permitir que
# a ordem do Excel escolha silenciosamente entre dois snapshots divergentes
# da MESMA remessa no MESMO dia. Colunas informativas JSONB ficam preservadas.
CAMPOS_CONSISTENCIA = {
    "sem_mov": (
        "base_codigo", "base_nome", "unidade_responsavel",
        "ultima_operacao", "ultima_movimentacao", "aging_dias",
    ),
    "retidos": (
        "base_codigo", "base_nome", "prevista_entrega", "atraso_dias",
        "motivo_nivel_1", "motivo_nivel_2",
    ),
}


def consultas_conflito(ind):
    """SQL parametrico para detectar divergencias sem escolher um registro arbitrario."""
    if ind not in CAMPOS_CONSISTENCIA:
        raise ValueError(f"Indicador invalido: {ind}")
    campos = CAMPOS_CONSISTENCIA[ind]
    # O numero de PEDIDOS vem de colunas distintas da planilha: C no
    # Sem Mov, B nos Retidos. Omissao desse campo deixaria o importador
    # escolher um peso arbitrario para a mesma remessa no mesmo dia.
    coluna_pedidos = "C" if ind == "sem_mov" else "B"
    def assinatura(prefixo=""):
        valores = [f"{prefixo}{c}" for c in campos]
        valores.append(
            f"COALESCE(({prefixo}dados_originais->>'{coluna_pedidos}'), '')"
        )
        return ", ".join(valores)
    assinatura_origem = assinatura()
    assinatura_stg = assinatura("s.")
    assinatura_atual = assinatura("atual.")
    tabela = f"jt_reconstrucao.{ind}"
    dentro = (
        "SELECT data, remessa, COUNT(*)::bigint "
        "FROM stg_jtr "
        "GROUP BY data, remessa "
        f"HAVING COUNT(DISTINCT ROW({assinatura_origem})) > 1 "
        "LIMIT 1"
    )
    anterior = (
        "SELECT s.data, s.remessa "
        f"FROM stg_jtr AS s JOIN {tabela} AS atual "
        "ON atual.data = s.data AND atual.remessa = s.remessa "
        f"WHERE ROW({assinatura_stg}) IS DISTINCT FROM "
        f"ROW({assinatura_atual}) LIMIT 1"
    )
    return dentro, anterior


REGEX_CODIGO = re.compile(r"(?<!\d)\d{5,8}(?!\d)")
REGEX_DIAS = re.compile(r"(?<!\d)(\d+)(?:[.,]0+)?\s*(?:dias?|days?|天)?", re.I)


def somente_xlsx(entrada, filtro, estrito=True):
    """Somente as duas subpastas, sem ZIPs nem arquivos de outro indicador."""
    selecionados = {}
    for subpasta in ("sem_mov", "retidos"):
        pasta = entrada / subpasta
        if not pasta.is_dir():
            raise RuntimeError(f"Pasta obrigatoria nao encontrada: {pasta}")
        arquivos = sorted(
            (
                path for path in pasta.glob("*.xlsx")
                if path.is_file() and not path.name.startswith("~$")
                and tipo(path.name) == subpasta
                and (not filtro or filtro in path.name)
            ),
            key=lambda p: p.name.casefold(),
        )
        if estrito and len(arquivos) != 10:
            raise RuntimeError(
                f"{subpasta}: esperados 10 XLSX, encontrados {len(arquivos)}. "
                "ZIPs sao ignorados. Para futuras cargas use --novos."
            )
        selecionados[subpasta] = arquivos
    return selecionados


def ler_contagens_auditoria():
    """Aproveita o JSON ja gerado; NAO relê XLSX nem reaudita arquivos."""
    if not AUDIT.is_file():
        return {}
    try:
        dados = json.loads(AUDIT.read_text(encoding="utf-8-sig"))
        out = {}
        for item in dados.get("arquivos", []):
            nome = str(item.get("arquivo", "")).replace("\\", "/")
            # Ignora entradas de ZIP: usa apenas a fonte XLSX individual.
            if " :: " in nome or not nome.endswith(".xlsx"):
                continue
            if nome.startswith("sem_mov/") or nome.startswith("retidos/"):
                out[nome] = {
                    "linhas": int(item.get("linhas", 0)),
                    "datas_A": item.get("datas_A", {}),
                }
        return out
    except (OSError, ValueError, TypeError) as exc:
        print(f"AVISO: JSON da auditoria nao aproveitavel: {exc}", flush=True)
        return {}


def plano(entrada, grupos, inicio, audit, mostrar=True):
    """Datas propostas para Retidos = ordenacao dos NOMES, nunca timestamp."""
    dias_cobertos = max(10, len(grupos['retidos']))
    limite = inicio + timedelta(days=dias_cobertos - 1)
    mapeamento = {}
    for ind, arquivos in grupos.items():
        for i, path in enumerate(arquivos):
            relativo = str(path.relative_to(entrada)).replace("\\", "/")
            info = audit.get(relativo, {})
            data_proposta = inicio + timedelta(days=i) if ind == "retidos" else None
            mapeamento[(ind, path.name)] = data_proposta
            if mostrar:
                print(
                    f"  {ind.upper():8s} | {path.name} | "
                    f"data_proposta={data_proposta or '(A de cada linha)'} | "
                    f"linhas_auditadas={info.get('linhas', 'nao disponivel')}",
                    flush=True,
                )
                if ind == "sem_mov" and info.get("datas_A"):
                    datas = info["datas_A"]
                    print(f"    Datas presentes na coluna A (auditoria anterior): {datas}")
    if mostrar:
        print(f"PERIODO ADMITIDO SEM MOV: {inicio} ate {limite}.")
        print(f"RETIDOS: ordem proposta {inicio} ate {limite}; confirmar pelo JMS.")
        print("ARQUIVOS ZIP E RELATORIO OUTLET: NAO selecionados.")
    return mapeamento


def ler_datas_retidos_confirmadas(manifesto, arquivos):
    """Exige data real e evidencia JMS POR ARQUIVO, nunca a data do download.

    Aceita o CSV gerado por auditar_homologacao_jms.py apos preencher os
    campos data_real_confirmada_no_jms e evidencia_jms. Nao infere dias.
    """
    manifesto = Path(manifesto)
    if not manifesto.is_file():
        raise ValueError(f"Manifesto de datas Retidos nao encontrado: {manifesto}")
    with manifesto.open("r", encoding="utf-8-sig", newline="") as arq:
        leitor = csv.DictReader(arq, delimiter=";")
        obrigatorias = {
            "arquivo_xlsx", "data_real_confirmada_no_jms", "evidencia_jms",
        }
        if not obrigatorias.issubset(set(leitor.fieldnames or [])):
            raise ValueError(
                f"Manifesto Retidos sem colunas: "
                f"{sorted(obrigatorias - set(leitor.fieldnames or []))}"
            )
        datas = {}
        for item in leitor:
            nome = str(item.get("arquivo_xlsx") or "").strip()
            data_txt = str(item.get("data_real_confirmada_no_jms") or "").strip()
            prova = str(item.get("evidencia_jms") or "").strip()
            if not nome:
                continue
            if nome in datas:
                raise ValueError(f"Manifesto Retidos com arquivo repetido: {nome}")
            if not data_txt and not prova:
                # Permitido em linhas fora da carga selecionada.
                continue
            if not data_txt or not prova:
                raise ValueError(
                    f"Retidos {nome}: data e evidencia JMS sao obrigatorias juntas."
                )
            try:
                dia = date.fromisoformat(data_txt)
            except ValueError as exc:
                raise ValueError(
                    f"Retidos {nome}: data invalida {data_txt!r}."
                ) from exc
            datas[nome] = dia
    selecionados = [p.name for p in arquivos]
    faltantes = [nome for nome in selecionados if nome not in datas]
    if faltantes:
        raise ValueError(
            "Datas Retidos nao confirmadas no JMS: "
            + ", ".join(faltantes[:5]) + ("..." if len(faltantes) > 5 else "")
        )
    return {nome: datas[nome] for nome in selecionados}


def normalizar_numero(valor):
    txt = str(valor or "").strip()
    return txt[:-2] if re.fullmatch(r"\d+\.0", txt) else txt


def envelhecimento(v):
    s = str(v or "").strip()
    if not s:
        return None
    f = re.fullmatch(r"\d+(?:[.,]0+)?", s)
    if f:
        return int(float(s.replace(",", ".")))
    m = re.search(r"exceed(?:ed)?\s*(\d+)\s*day", s, flags=re.I)
    if m:
        return int(m.group(1)) + 1
    m = re.search(r"(?:acima|mais|maior|over|above|超过|超)\s*(?:de|than)?\s*(\d+)", s, re.I)
    if m:
        return int(m.group(1)) + 1
    m = REGEX_DIAS.search(s)
    if m:
        return int(m.group(1))
    return None


def data_iso(v):
    s = fmt_date(v)
    return date.fromisoformat(s) if s else None


def fonte_xlsx(path, ind):
    """Yield detalhado por worksheet de todas as linhas, streaming XML."""
    encontrou = False
    with zipfile.ZipFile(path) as z:
        strings = compart_strings(z)
        abas = sorted(
            x for x in z.namelist()
            if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", x)
        )
        for aba in abas:
            header = None
            for numero, row in linhas_xlsx(z, aba, strings):
                if header is None:
                    if numero > 20:
                        break
                    if eh_cabecalho(ind, row):
                        header = row
                        encontrou = True
                        if ind == "sem_mov":
                            if not {"K", "M", "N", "O", "U"}.issubset(header):
                                raise ValueError(
                                    f"{path.name}/{aba}: faltam K/M/N/O/U no cabecalho"
                                )
                            # No XLSX ORIGINAL do JMS, N=Proxima parada,
                            # O=Aging (faixas), M=horario ultima operacao.
                            # Jamais interpretar N como numero de dias!
                            cab_n = str(header.get("N") or "").casefold()
                            cab_o = str(header.get("O") or "").casefold()
                            if "parada" not in cab_n or "aging" not in cab_o:
                                raise ValueError(
                                    f"{path.name}/{aba}: layout de aging divergente: "
                                    f"N={header.get('N')!r} O={header.get('O')!r}. "
                                    "Bloqueado para nao tratar Proxima parada como aging."
                                )
                        else:
                            if not {"N", "U", "V"}.issubset(header):
                                raise ValueError(
                                    f"{path.name}/{aba}: faltam N/U/V no cabecalho"
                                )
                    continue
                if any(str(v or "").strip() for v in row.values()):
                    yield aba, numero, row
    if not encontrou:
        raise ValueError(f"Nenhuma aba valida de {ind} em {path.name}")


def montar_registro(ind, row, aba, numero, arquivo, inicio, dia_retidos, dias_cobertos=10):
    bruto = {k: str(v) for k, v in row.items() if v is not None and str(v).strip()}
    if ind == "sem_mov":
        dia = data_iso(row.get("A"))
        if dia is None:
            raise ValueError(
                f"{arquivo}:{aba}:{numero}: data operacional A invalida: {row.get('A')!r}"
            )
        if not inicio <= dia <= inicio + timedelta(days=dias_cobertos - 1):
            raise ValueError(f"{arquivo}:{numero}: data A {dia} fora da faixa")
        remessa = normalizar_numero(row.get("B"))
        unidade = str(row.get("U") or "").strip()
        m = REGEX_CODIGO.search(unidade)
        codigo = m.group(0) if m else None
        ultima = data_iso(row.get("M"))
        if ultima and ultima > dia:
            raise ValueError(
                f"{arquivo}:{numero}: ultima movimentacao M posterior a A"
            )
        # N = Proxima parada (pode conter codigos numericos de bases).
        # O = Aging categorico do JMS (Exceed N days ...), preservado no JSONB.
        # Para o filtro exato de 4+/11+, usar A - data(M), nunca N.
        # Nao usar o limite de uma faixa O como se fosse dia exato.
        n = max(0, (dia - ultima).days) if ultima else None
        origem = "A-M (N=proxima_parada; O=faixa)" if ultima else "sem M valido"
        if n is not None and (n < 0 or n > 3650):
            raise ValueError(f"{arquivo}:{numero}: aging suspeito: {n}")
        return (
            dia, remessa, codigo, unidade or None, unidade or None,
            str(row.get("K") or "").strip() or None, ultima, n, origem,
            arquivo, aba, numero, Jsonb(bruto),
        ), n is None

    if dia_retidos is None:
        raise ValueError("Retidos exige data operacional explicitamente confirmada")
    remessa = normalizar_numero(row.get("A"))
    prevista = data_iso(row.get("N"))
    if prevista is None:
        raise ValueError(
            f"{arquivo}:{aba}:{numero}: data prevista N invalida "
            f"para remessa {remessa}"
        )
    atraso = max(0, (dia_retidos - prevista).days)
    if atraso > 3650:
        raise ValueError(f"{arquivo}:{numero}: atraso suspeito: {atraso}")
    return (
        dia_retidos, remessa,
        normalizar_numero(row.get("D")) or None,
        str(row.get("C") or "").strip() or None,
        prevista, atraso,
        str(row.get("U") or "").strip() or None,
        str(row.get("V") or "").strip() or None,
        arquivo, aba, numero, Jsonb(bruto),
    ), False


def conectar():
    host = os.getenv("JT_DB_HOST", "192.168.56.10")
    port = int(os.getenv("JT_DB_PORT", "5432"))
    db = os.getenv("JT_DB_NAME", "jt_indicadores")
    user = os.getenv("JT_DB_USER", "jt_app")
    senha = os.getenv("JT_DB_PASSWORD") or getpass.getpass(
        f"Senha PostgreSQL de {user}@{host}/{db}: "
    )
    return psycopg.connect(
        host=host, port=port, dbname=db, user=user, password=senha,
        connect_timeout=12, autocommit=True, options="-c statement_timeout=0",
    )


def garantir_schema(conn):
    if not SQL_FILE.is_file():
        raise RuntimeError(f"SQL da estrutura nao encontrado: {SQL_FILE}")
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            if cur.fetchone()[0] != "jt_indicadores":
                raise RuntimeError("Banco diferente de jt_indicadores. Bloqueado.")
            cur.execute(SQL_FILE.read_text(encoding="utf-8"))
    print("ESTRUTURA jt_reconstrucao pronta; legado public.* preservado.")


def consultar_carga(conn, indicador, arquivo):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT tamanho_bytes, modificado_ns, linhas_lidas, linhas_importadas "
            "FROM jt_reconstrucao.cargas WHERE indicador=%s AND arquivo=%s",
            (indicador, arquivo),
        )
        return cur.fetchone()


def importar_arquivo(conn, ind, arquivo, entrada, inicio, dia_retidos, audit, dias_cobertos=10):
    nome = arquivo.name
    st = arquivo.stat()
    anterior = consultar_carga(conn, ind, nome)
    if anterior and ind == "retidos":
        # Mesmo um arquivo ja carregado deve refletir a data CONFIRMADA:
        # a primeira carga de 23/11-02/12 usou datas inferidas.
        with conn.cursor() as cur:
            cur.execute(
                "SELECT MIN(data), MAX(data) "
                "FROM jt_reconstrucao.retidos WHERE arquivo_origem = %s",
                (nome,),
            )
            minimo, maximo = cur.fetchone()
            if minimo != dia_retidos or maximo != dia_retidos:
                raise RuntimeError(
                    f"Retidos {nome}: data antiga no banco {minimo}..{maximo}, "
                    f"mas JMS confirmou {dia_retidos}. Reconciliar a carga "
                    "em transacao controlada; NAO sobrescrever silenciosamente."
                )
    if anterior:
        if (int(anterior[0]), int(anterior[1])) == (st.st_size, st.st_mtime_ns):
            print(f"JA IMPORTADO - IGNORANDO: {ind}/{nome}")
            return "ignorado"
        raise RuntimeError(
            f"Arquivo {nome} mudou de tamanho/data desde a carga anterior. "
            "Reimportacao bloqueada para nao misturar snapshots."
        )

    cols = COLUNAS[ind]
    colunas = ", ".join(cols)
    tabela = f"jt_reconstrucao.{ind}"
    origem = str(arquivo.relative_to(entrada)).replace("\\", "/")
    esperados = audit.get(origem, {}).get("linhas", 0)
    lidos = 0
    sem_aging = 0

    # Cada XLSX tem transacao propria; na falha, tudo do arquivo volta atras.
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                f"CREATE TEMP TABLE stg_jtr (LIKE {tabela} INCLUDING DEFAULTS) "
                "ON COMMIT DROP"
            )
            with cur.copy(
                f"COPY stg_jtr ({colunas}) FROM STDIN"
            ) as copy:
                for aba, numero, row in fonte_xlsx(arquivo, ind):
                    valor, sem_age = montar_registro(
                        ind, row, aba, numero, nome, inicio, dia_retidos,
                        dias_cobertos
                    )
                    if not valor[1] or len(valor[1]) < 8:
                        raise ValueError(
                            f"{nome}:{aba}:{numero}: remessa invalida {valor[1]!r}"
                        )
                    copy.write_row(valor)
                    lidos += 1
                    sem_aging += bool(sem_age)
                    if lidos % 100000 == 0:
                        print(
                            f"  {ind}/{nome}: {lidos:,} linhas em staging...",
                            flush=True,
                        )
            if lidos == 0:
                raise ValueError(f"{nome}: arquivo sem remessas")
            if esperados and lidos != esperados:
                raise ValueError(
                    f"{nome}: {lidos:,} linhas lidas, mas auditoria anterior "
                    f"registrou {esperados:,}. Carga cancelada."
                )
            if sem_aging / lidos > 0.01:
                raise ValueError(
                    f"{nome}: {sem_aging:,} linhas sem aging ({sem_aging/lidos:.2%}). "
                    "Mais de 1%: revisar N/M antes da carga."
                )
            # A regra do painel e uma remessa POR DIA. Duplicatas
            # identicas sao aceitaveis, mas informacoes conflitantes
            # nao podem ser escolhidas com ORDER BY linha_origem.
            sql_dentro, sql_existente = consultas_conflito(ind)
            cur.execute(sql_dentro)
            conflito = cur.fetchone()
            if conflito is not None:
                raise ValueError(
                    f"{ind}/{nome}: remessa repetida com DADOS DIFERENTES "
                    f"no mesmo dia: {conflito}. Nenhuma linha importada."
                )
            # Nao ocultar revisao de uma remessa existente por ON CONFLICT
            # DO NOTHING: se for diferente, o operador precisa auditar.
            cur.execute(sql_existente)
            conflito = cur.fetchone()
            if conflito is not None:
                raise ValueError(
                    f"{ind}/{nome}: snapshot ja carregado diverge da nova "
                    f"fonte em {conflito}. Reimportacao automatica bloqueada."
                )
            cur.execute(
                f"INSERT INTO {tabela} ({colunas}) "
                f"SELECT DISTINCT ON (data, remessa) {colunas} FROM stg_jtr "
                "ORDER BY data, remessa, linha_origem DESC "
                "ON CONFLICT (data, remessa) DO NOTHING"
            )
            novos = cur.rowcount
            cur.execute(
                "INSERT INTO jt_reconstrucao.cargas "
                "(indicador,arquivo,tamanho_bytes,modificado_ns,"
                "linhas_lidas,linhas_importadas,sem_aging) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (ind, nome, st.st_size, st.st_mtime_ns, lidos, novos, sem_aging),
            )
    print(
        f"CONFIRMADO {ind}/{nome}: {lidos:,} linhas de origem, "
        f"{novos:,} registros novos, {sem_aging:,} sem aging; COMMIT.",
        flush=True,
    )
    return "importado"


def resumo_final(conn):
    with conn.cursor() as cur:
        for ind in ("sem_mov", "retidos"):
            cur.execute(
                f"SELECT COUNT(*)::bigint, COUNT(DISTINCT remessa)::bigint, "
                f"MIN(data), MAX(data) FROM jt_reconstrucao.{ind}"
            )
            linhas, unicos, primeira, ultima = cur.fetchone()
            print(
                f"{ind.upper()}: {linhas:,} snapshots (data+remessa) | "
                f"{unicos:,} remessas globais distintas | "
                f"{primeira} a {ultima}"
            )
        cur.execute(
            "SELECT indicador, COUNT(*)::int FROM jt_reconstrucao.cargas "
            "GROUP BY indicador ORDER BY indicador"
        )
        print("CONTROLE DE ARQUIVOS:", dict(cur.fetchall()))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--entrada", default=str(ROOT / "dados"))
    ap.add_argument("--filtro", default="20261203",
                    help="Texto no nome XLSX. Use --filtro '' com --novos.")
    ap.add_argument("--inicio-retidos", default="2026-11-23")
    ap.add_argument("--aplicar", action="store_true",
                    help="Cria colunas e importa dados APENAS no schema jt_reconstrucao.")
    ap.add_argument("--confirmar-ordem-retidos", action="store_true",
                    help="LEGADO: nao autoriza mais inferir datas. Use --manifesto-datas-retidos.")
    ap.add_argument("--manifesto-datas-retidos",
                    help="CSV auditado com data_real_confirmada_no_jms e evidencia_jms "
                         "para cada XLSX Retidos; requerido para --aplicar.")
    ap.add_argument("--novos", action="store_true",
                    help="Permite mais/menos de 10 fontes por indicador.")
    args = ap.parse_args()

    entrada = Path(os.path.expanduser(os.path.expandvars(args.entrada))).resolve()
    inicio = date.fromisoformat(args.inicio_retidos)
    selecionados = somente_xlsx(entrada, args.filtro, estrito=not args.novos)
    print(
        f"FONTES: {len(selecionados['sem_mov'])} Sem Mov + "
        f"{len(selecionados['retidos'])} Retidos, apenas XLSX soltos.",
        flush=True,
    )
    audit = ler_contagens_auditoria()
    datas = plano(entrada, selecionados, inicio, audit)
    dias_cobertos = max(10, len(selecionados['retidos']))
    if not args.aplicar:
        print("PLANEJAMENTO CONCLUIDO. Nenhuma planilha foi relida.")
        print("Nenhuma conexao ao PostgreSQL. Use --aplicar para importar.")
        return

    if selecionados["retidos"]:
        if not args.manifesto_datas_retidos:
            raise RuntimeError(
                "Retidos: --confirmar-ordem-retidos NAO comprova as datas JMS. "
                "Para --aplicar, informe --manifesto-datas-retidos com "
                "data_real_confirmada_no_jms + evidencia_jms por arquivo. "
                "Nenhuma carga executada."
            )
        conferidas = ler_datas_retidos_confirmadas(
            args.manifesto_datas_retidos, selecionados["retidos"]
        )
        datas.update({
            ("retidos", nome): dia for nome, dia in conferidas.items()
        })
        print("RETIDOS: cada data veio do manifesto JMS, nao da ordem dos XLSX.")
    with conectar() as conn:
        garantir_schema(conn)
        for ind in ("sem_mov", "retidos"):
            for path in selecionados[ind]:
                print(f"INICIANDO {ind}/{path.name}", flush=True)
                importar_arquivo(
                    conn, ind, path, entrada, inicio,
                    datas[(ind, path.name)], audit, dias_cobertos,
                )
        resumo_final(conn)
    print("RECONSTRUCAO INCREMENTAL FINALIZADA NO SCHEMA NOVO.")
    print("A DASHBOARD LEGADA E O OUTLET NAO FORAM ALTERADOS.")


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print(f"ERRO: {exc}", file=sys.stderr, flush=True)
        sys.exit(1)
