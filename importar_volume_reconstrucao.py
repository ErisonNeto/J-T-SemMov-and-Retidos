# -*- coding: utf-8 -*-
r"""Volumetria Outlet da NOVA reconstrucao: % = aging 4+ / (coletada + saida).

PREVIA sem alterar banco:
    python importar_volume_reconstrucao.py --arquivo "CAMINHO_DO_XLSX"

APLICAR exclusivamente em jt_reconstrucao:
    python importar_volume_reconstrucao.py --arquivo "CAMINHO_DO_XLSX" --aplicar

Se --arquivo for omitido, procura o export 20261203153616 em
dados/ e Downloads/; se houver mais de um conteudo, bloqueia.
NAO toca nos 20 XLSX de Sem Mov/Retidos; nao altera public.* nem Render.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta
from hashlib import sha256
import getpass
import os
from pathlib import Path
import re
import sys
import unicodedata

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent
SQL_FILE = ROOT / "sql" / "volume_reconstrucao_v1.sql"
TIMESTAMP_REFERENCIA = "20261203153616"
COLUNAS = (
    "data", "base_codigo", "base_nome", "franqueado", "uf", "cidade",
    "coletada", "expedida", "recebida", "saida_entrega",
    "entregue_assinatura", "arquivo_origem",
)
METRICAS = (
    "coletada", "expedida", "recebida", "saida_entrega",
    "entregue_assinatura",
)
CABECALHOS = {
    "data": "Data",
    "base_codigo": "Código da base",
    "base_nome": "Nome da filial",
    "franqueado": "Nome do franqueado",
    "uf": "Estado",
    "cidade": "Cidade",
    "coletada": "Quantidade coletada",
    "expedida": "Quantidade expedida",
    "recebida": "Quantidade recebida",
    "saida_entrega": "Quantidade com saída para entrega",
    "entregue_assinatura": "Quantidade entregue com assinatura",
}
REFERENCIA = {
    "linhas": 4227,
    "data_min": date(2026, 11, 23),
    "data_max": date(2026, 12, 2),
    "metricas": (638275, 687793, 4695276, 5210223, 4060332),
}


def norm(valor):
    s = unicodedata.normalize("NFKD", str(valor or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def codigo(valor):
    s = str(valor or "").strip()
    if re.fullmatch(r"\d+\.0+", s):
        s = s.split(".", 1)[0]
    if not re.fullmatch(r"\d{3,10}", s):
        raise ValueError(f"Codigo de base invalido: {valor!r}")
    return s


def numero(valor):
    if valor is None or str(valor).strip() == "":
        return 0
    if isinstance(valor, bool):
        raise ValueError(f"Quantidade booleana invalida: {valor!r}")
    if isinstance(valor, int):
        n = valor
    elif isinstance(valor, float):
        if not valor.is_integer():
            raise ValueError(f"Quantidade fracionaria invalida: {valor!r}")
        n = int(valor)
    else:
        s = str(valor).strip().replace(" ", "").replace("\u00a0", "")
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", s):
            s = s.replace(".", "")
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+", s):
            s = s.replace(",", "")
        if not re.fullmatch(r"\d+", s):
            raise ValueError(f"Quantidade nao inteira: {valor!r}")
        n = int(s)
    if n < 0:
        raise ValueError("Quantidade negativa nao permitida")
    return n


def dia(valor):
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    if isinstance(valor, (int, float)) and 20000 <= valor <= 80000:
        return date(1899, 12, 30) + timedelta(days=int(valor))
    s = str(valor or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Data operacional invalida: {valor!r}")


def sha_arquivo(path):
    h = sha256()
    with path.open("rb") as fp:
        for bloco in iter(lambda: fp.read(1024 * 1024), b""):
            h.update(bloco)
    return h.hexdigest()


def arquivo_entrada(path_texto):
    if path_texto:
        caminho = Path(os.path.expandvars(os.path.expanduser(path_texto))).resolve()
        if not caminho.is_file() or caminho.suffix.lower() != ".xlsx":
            raise ValueError(f"Arquivo XLSX nao encontrado: {caminho}")
        return caminho

    candidatos = []
    for pasta in (ROOT / "dados", Path.home() / "Downloads"):
        if pasta.is_dir():
            candidatos += [
                p for p in pasta.rglob("*.xlsx")
                if "volume de negocios do outlet" in norm(p.name)
                and TIMESTAMP_REFERENCIA in p.name
            ]
    if not candidatos:
        raise ValueError(
            "Nao localizei o XLSX de Outlet 20261203153616. "
            "Use --arquivo com o caminho completo."
        )
    hashes = {sha_arquivo(p) for p in candidatos}
    if len(hashes) != 1:
        raise ValueError(
            "Encontrei exportacoes diferentes com mesmo horario. "
            "Informe --arquivo com o XLSX correto."
        )
    return sorted(candidatos, key=lambda p: (len(p.parts), str(p)))[0]


def extrair(path):
    """Valida os 11 cabecalhos pelo nome, nao pela posicao da coluna."""
    wb = load_workbook(path, data_only=True, read_only=True)
    try:
        candidatos = []
        for ws in wb.worksheets:
            if ws.max_row is None or ws.max_row <= 1:
                ws.reset_dimensions()
            cabecalho = None
            numero_cab = None
            for num_linha, row in enumerate(ws.iter_rows(
                    min_row=1, max_row=10, values_only=True), 1):
                encontrados = {}
                for i, val in enumerate(row):
                    s = norm(val)
                    for campo, nome in CABECALHOS.items():
                        if s == norm(nome):
                            encontrados[campo] = i
                if len(encontrados) == len(CABECALHOS):
                    cabecalho = encontrados
                    numero_cab = num_linha
                    break
            if cabecalho:
                candidatos.append((ws, cabecalho, numero_cab))
        if len(candidatos) != 1:
            raise RuntimeError(
                f"Esperada exatamente uma aba com os 11 cabecalhos "
                f"Outlet. Abas elegiveis: {[ws.title for ws, _, _ in candidatos]}"
            )
        ws, cab, numero_cab = candidatos[0]
        print(f"LAYOUT CONFERIDO: {ws.title} | linha de cabecalho {numero_cab}")
        registros = []
        vistos = set()
        por_franqueado = defaultdict(lambda: [0, 0, 0])
        datas = set()
        for n, linha in enumerate(ws.iter_rows(values_only=True), start=1):
            if n <= numero_cab or not any(v is not None for v in linha):
                continue
            try:
                d = dia(linha[cab["data"]])
                c = codigo(linha[cab["base_codigo"]])
                valores = [numero(linha[cab[k]]) for k in METRICAS]
            except (ValueError, IndexError) as exc:
                raise ValueError(f"Outlet {ws.title}, linha {n}: {exc}") from exc
            chave = (d, c)
            if chave in vistos:
                raise ValueError(
                    f"Duplicidade data+base em Outlet, linha {n}: {d}/{c}. "
                    "Revisar exportacao, nao somar automaticamente."
                )
            vistos.add(chave)
            datas.add(d)
            franqueado = str(linha[cab["franqueado"]] or "").strip()
            if not franqueado:
                raise ValueError(f"Outlet linha {n}: franqueado vazio")
            por_franqueado[franqueado][0] += 1
            por_franqueado[franqueado][1] += valores[0]
            por_franqueado[franqueado][2] += valores[3]
            registros.append((
                d, c,
                str(linha[cab["base_nome"]] or "").strip() or None,
                franqueado,
                str(linha[cab["uf"]] or "").strip() or None,
                str(linha[cab["cidade"]] or "").strip() or None,
                *valores, path.name,
            ))
        if not registros:
            raise RuntimeError("Nenhuma linha de volumetria Outlet encontrada")
        return registros, por_franqueado, datas
    finally:
        wb.close()


def validar_exportacao_referencia(path, registros, datas):
    if TIMESTAMP_REFERENCIA not in path.name:
        return
    totais = tuple(sum(r[6 + i] for r in registros) for i in range(5))
    if (len(registros) != REFERENCIA["linhas"]
            or min(datas) != REFERENCIA["data_min"]
            or max(datas) != REFERENCIA["data_max"]
            or totais != REFERENCIA["metricas"]):
        raise RuntimeError(
            "A planilha 20261203153616 NAO confere com a auditoria "
            f"recebida: linhas={len(registros)}, datas={min(datas)}.."
            f"{max(datas)}, totais={totais}. Nenhuma carga permitida."
        )
    print("REFERENCIA 03/12: 4.227 linhas, periodo e todas as 5 somas CONFEREM.")


def conexao():
    import psycopg
    host = os.getenv("JT_DB_HOST", "192.168.56.10")
    port = int(os.getenv("JT_DB_PORT", "5432"))
    db = os.getenv("JT_DB_NAME", "jt_indicadores")
    user = os.getenv("JT_DB_USER", "jt_app")
    senha = os.getenv("JT_DB_PASSWORD") or getpass.getpass(
        f"Senha PostgreSQL de {user}@{host}/{db}: "
    )
    return psycopg.connect(
        host=host, port=port, dbname=db, user=user,
        password=senha, connect_timeout=12,
        options="-c statement_timeout=0",
    )


def aplicar(path, registros, hash_):
    if not SQL_FILE.is_file():
        raise RuntimeError(f"Script SQL nao encontrado: {SQL_FILE}")
    with conexao() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            if cur.fetchone()[0] != "jt_indicadores":
                raise RuntimeError("Banco diferente de jt_indicadores. Carga bloqueada.")
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(SQL_FILE.read_text(encoding="utf-8"))
                cur.execute(
                    "SELECT linhas FROM jt_reconstrucao.cargas_outlet "
                    "WHERE sha256 = %s", (hash_,)
                )
                anterior = cur.fetchone()
                if anterior:
                    print(f"ARQUIVO JA IMPORTADO: {anterior[0]} linhas. SKIP sem inserir.")
                    return
                cur.execute(
                    "CREATE TEMP TABLE stg_volume_jtr "
                    "(LIKE jt_reconstrucao.volume_diario INCLUDING DEFAULTS) "
                    "ON COMMIT DROP"
                )
                cols = ", ".join(COLUNAS)
                with cur.copy(
                    f"COPY stg_volume_jtr ({cols}) FROM STDIN"
                ) as cp:
                    for row in registros:
                        cp.write_row(row)
                cur.execute(
                    "SELECT COUNT(*) FROM stg_volume_jtr AS s "
                    "JOIN jt_reconstrucao.volume_diario AS v "
                    "ON v.data=s.data AND v.base_codigo=s.base_codigo"
                )
                colisoes = int(cur.fetchone()[0])
                if colisoes:
                    raise RuntimeError(
                        f"{colisoes} pares data+base ja existem na tabela. "
                        "Nao sobrepus historico; verificar antes de recarregar."
                    )
                cur.execute(
                    f"INSERT INTO jt_reconstrucao.volume_diario ({cols}) "
                    f"SELECT {cols} FROM stg_volume_jtr"
                )
                inseridas = cur.rowcount
                if inseridas != len(registros):
                    raise RuntimeError(
                        f"Esperadas {len(registros)} linhas; inseridas {inseridas}."
                    )
                cur.execute(
                    "INSERT INTO jt_reconstrucao.cargas_outlet "
                    "(sha256,arquivo,bytes,linhas) VALUES (%s,%s,%s,%s)",
                    (hash_, path.name, path.stat().st_size, inseridas),
                )
    print(
        f"COMMIT OK: {len(registros):,} linhas na "
        "jt_reconstrucao.volume_diario; legado e Outlet publico preservados."
    )
    print(
        "A view jt_reconstrucao.previa_percentuais_volume "
        "e somente uma pre-visualizacao, ainda sem reconciliacao Gestao Orlean."
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--arquivo", default="")
    p.add_argument("--aplicar", action="store_true")
    args = p.parse_args()
    arquivo = arquivo_entrada(args.arquivo)
    print(f"ARQUIVO OUTLET: {arquivo}")
    registros, por_franqueado, datas = extrair(arquivo)
    validar_exportacao_referencia(arquivo, registros, datas)
    somas = [sum(row[6 + i] for row in registros) for i in range(5)]
    print(f"LINHAS: {len(registros):,} | DATAS: {min(datas)} ate {max(datas)}")
    for k, n in zip(METRICAS, somas):
        print(f"  {k}: {n:,}")
    print(f"  DENOMINADOR NACIONAL J+M: {somas[0]+somas[3]:,}")
    for fr in sorted(por_franqueado):
        lidas, coleta, saida = por_franqueado[fr]
        print(f"  {fr}: {lidas:,} linhas | J+M={coleta+saida:,}")
    if not args.aplicar:
        print("MODO PREVIA. Nada enviado ao PostgreSQL.")
        return
    aplicar(arquivo, registros, sha_arquivo(arquivo))


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print(f"ERRO OUTLET: {exc}", file=sys.stderr)
        sys.exit(1)
