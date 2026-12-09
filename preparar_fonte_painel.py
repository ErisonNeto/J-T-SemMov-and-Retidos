# -*- coding: utf-8 -*-
r"""Prepara a fonte reconstruida do painel no PostgreSQL, SEM ativar Render.

Preflight (SELECT, sem alterar nenhuma tabela):
  .\.venv\Scripts\python.exe .\preparar_fonte_painel.py

Materializa apenas jt_reconstrucao.painel_detalhe_v1:
  .\.venv\Scripts\python.exe .\preparar_fonte_painel.py --aplicar

IMPORTANTE: Retidos 23/11-02/12 foi datado por ORDEM DOS ARQUIVOS.
Isso ainda precisa ser confirmado com a selecao de datas no JMS antes
da liberacao oficial no Render. A construcao da fonte NAO promove o KPI.
"""
from __future__ import annotations

import argparse
import getpass
import os
from pathlib import Path
import sys
from collections import Counter

import psycopg

SQL = Path(__file__).resolve().parent / "sql" / "painel_reconstrucao_v1.sql"
VIEW = "jt_reconstrucao.painel_detalhe_v1"


def conectar():
    host = os.getenv("JT_DB_HOST", "192.168.56.10")
    database = os.getenv("JT_DB_NAME", "jt_indicadores")
    user = os.getenv("JT_DB_USER", "jt_app")
    password = os.getenv("JT_DB_PASSWORD") or getpass.getpass(
        f"Senha PostgreSQL de {user}@{host}/{database}: "
    )
    return psycopg.connect(
        host=host, dbname=database, user=user, password=password,
        port=int(os.getenv("JT_DB_PORT", "5432")), connect_timeout=15,
        options="-c statement_timeout=0",
    )


def validar_tabelas(cur):
    cur.execute("SELECT current_database()")
    if cur.fetchone()[0] != "jt_indicadores":
        raise RuntimeError("Banco inesperado: ABORTADO.")
    for table in (
        "jt_reconstrucao.sem_mov", "jt_reconstrucao.retidos",
        "jt_reconstrucao.volume_diario", "public.jt_gestao_bases",
        "public.jt_arbitragem_ocorrencias",
    ):
        cur.execute("SELECT to_regclass(%s)", (table,))
        if cur.fetchone()[0] is None:
            raise RuntimeError(f"Fonte ausente: {table}. ABORTADO.")


def cobertura(cur):
    fontes = {}
    for indicador, tabela in (
        ("sem_mov", "jt_reconstrucao.sem_mov"),
        ("retidos", "jt_reconstrucao.retidos"),
        ("volume", "jt_reconstrucao.volume_diario"),
    ):
        cur.execute(f"SELECT COUNT(*)::bigint, MIN(data), MAX(data), COUNT(DISTINCT data) FROM {tabela}")
        registros, inicio, fim, dias = cur.fetchone()
        fontes[indicador] = (int(registros), str(inicio), str(fim), int(dias))
        print(f"{indicador.upper()}: {registros:,} linhas, "
              f"{inicio} a {fim} ({dias} dias).")
        if not registros or dias != 10 or str(inicio) != "2026-11-23" or str(fim) != "2026-12-02":
            raise RuntimeError(
                f"{indicador}: recorte diferente dos 10 dias auditados. "
                "Nao materializar ate conferir a carga."
            )
    return fontes


def auditar_painel(cur):
    cur.execute(f"""
        SELECT indicador, COUNT(*)::bigint, MIN(data), MAX(data),
               COUNT(DISTINCT data)
        FROM {VIEW}
        GROUP BY indicador
        ORDER BY indicador
    """)
    resultado = {r[0]: r[1:] for r in cur.fetchall()}
    print("VIEW RECONSTRUIDA, APOS FILTRO POR ORLEAN/ARBITRAGEM:")
    for indicador in ("sem_mov", "retidos"):
        if indicador not in resultado:
            raise RuntimeError(f"Materializacao sem {indicador}; ROLLBACK.")
        registros, inicio, fim, dias = resultado[indicador]
        print(f"  {indicador}: {registros:,} linhas, {inicio} a {fim}, {dias} dia(s)")
        if registros <= 0 or dias < 7:
            raise RuntimeError(f"Cobertura insuficiente no {indicador}; ROLLBACK.")
    cur.execute(f"""
        SELECT indicador, data, remessa, COUNT(*)::bigint
        FROM {VIEW}
        GROUP BY indicador, data, remessa
        HAVING COUNT(*) > 1
        LIMIT 1
    """)
    duplicata = cur.fetchone()
    if duplicata:
        raise RuntimeError(f"Duplicacao por data/indicador/remessa: {duplicata}; ROLLBACK.")
    cur.execute(f"""
        SELECT COUNT(*) FILTER (WHERE aging_valor IS NULL)::bigint,
               COUNT(*) FILTER (WHERE pedidos IS NULL OR pedidos < 0)::bigint,
               COUNT(*)::bigint, COALESCE(SUM(pedidos), 0)::bigint,
               COUNT(*) FILTER (WHERE pedidos = 0)::bigint
        FROM {VIEW}
    """)
    sem_aging, invalidos, linhas, pedidos, zeros = cur.fetchone()
    print(f"PESO JMS: {linhas:,} linhas e {pedidos:,} pedidos "
          f"(Sem Mov coluna C, Retidos coluna B).")
    print(f"PEDIDOS ZERO NA FONTE JMS: {zeros:,} linhas preservadas.")
    if sem_aging or invalidos:
        raise RuntimeError(
            f"JMS invalido: sem_aging={sem_aging}, "
            f"pedidos_nulos_ou_negativos={invalidos}; ROLLBACK."
        )
    cur.execute(f"""
        SELECT indicador, data, COUNT(*)::bigint AS linhas,
               SUM(pedidos)::bigint AS pedidos
        FROM {VIEW}
        GROUP BY indicador, data ORDER BY indicador, data
    """)
    print("CONFERENCIA POR DIA: PONDERACAO JMS")
    for indicador, data, linhas, pedidos in cur.fetchall():
        print(f"  {indicador} {data}: {linhas:,} remessas; "
              f"{pedidos:,} pedidos")
    return resultado


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--aplicar", action="store_true",
                   help="Cria/reconstroi APENAS a materialized view em jt_reconstrucao")
    args = p.parse_args()

    with conectar() as conn:
        with conn.cursor() as cur:
            validar_tabelas(cur)
            fontes = cobertura(cur)
            cur.execute("SELECT to_regclass(%s)", (VIEW,))
            existe = cur.fetchone()[0] is not None
            print(f"FONTE DO PAINEL: {VIEW} {'existe' if existe else 'ainda nao existe'}.")
            if not args.aplicar:
                print("MODO PREVIA (somente SELECT). NENHUM DADO ALTERADO.")
                print("A confirmacao real das datas de Retidos no JMS continua pendente.")
                return
            if not SQL.is_file():
                raise RuntimeError(f"SQL faltando: {SQL}")
            print("CRIANDO/ATUALIZANDO MATERIALIZED VIEW DE TESTE...", flush=True)
            cur.execute(SQL.read_text(encoding="utf-8"))
            cur.execute(f"REFRESH MATERIALIZED VIEW {VIEW}")
            auditar_painel(cur)
            cur.execute(f"""
                CREATE UNIQUE INDEX IF NOT EXISTS ux_jtr_painel_v1_remessa
                ON {VIEW} (indicador, data, remessa)
            """)
            cur.execute(f"""
                CREATE INDEX IF NOT EXISTS ix_jtr_painel_v1_filtros
                ON {VIEW} (data, base_codigo, indicador, aging_valor)
            """)
            cur.execute(f"ANALYZE {VIEW}")
        conn.commit()
    print("COMMIT OK: materializacao em jt_reconstrucao apenas.")
    print("FONTE DO RENDER NAO ALTERADA. Nada em public.* foi escrito.")
    print("ATENCAO: datas de Retidos ainda sao INFERIDAS e NAO SAO KPI FINAL.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        sys.exit(1)
