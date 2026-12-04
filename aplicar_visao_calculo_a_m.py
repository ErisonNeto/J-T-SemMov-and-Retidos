# -*- coding: utf-8 -*-
r"""Confere Sem Mov: aging = data A menos data M; NAO usa coluna O ou N.

Modo padrao: somente SELECT no PostgreSQL. Nao abre Excel.
  python aplicar_visao_calculo_a_m.py

Atualiza SOMENTE a view diagnostica do esquema novo (nao altera remessas):
  python aplicar_visao_calculo_a_m.py --aplicar

Nao altera public.*, nem a tabela jt_reconstrucao.sem_mov.
"""
import argparse
import getpass
import os
from pathlib import Path
import sys

import psycopg

ROOT = Path(__file__).resolve().parent
VIEW_NAME = "jt_reconstrucao.previa_percentuais_volume"
SQL_FILE = ROOT / "sql" / "volume_reconstrucao_v1.sql"


def conectar(gravacao=False):
    senha = os.getenv("JT_DB_PASSWORD") or getpass.getpass(
        "Senha PostgreSQL jt_app: "
    )
    return psycopg.connect(
        host=os.getenv("JT_DB_HOST", "192.168.56.10"),
        port=int(os.getenv("JT_DB_PORT", "5432")),
        dbname=os.getenv("JT_DB_NAME", "jt_indicadores"),
        user=os.getenv("JT_DB_USER", "jt_app"),
        password=senha,
        connect_timeout=12,
        options=("-c statement_timeout=0" if gravacao else
                 "-c default_transaction_read_only=on -c statement_timeout=0"),
    )


def conferir(cur):
    cur.execute(
        """
        SELECT data,
            COUNT(*)::bigint,
            COUNT(*) FILTER (WHERE ultima_movimentacao IS NULL)::bigint,
            COUNT(*) FILTER (
                WHERE ultima_movimentacao IS NOT NULL AND
                      aging_dias IS DISTINCT FROM
                      GREATEST(0, data - ultima_movimentacao)
            )::bigint,
            COUNT(*) FILTER (WHERE aging_dias > 3)::bigint,
            COUNT(*) FILTER (
                WHERE ultima_movimentacao IS NOT NULL
                AND data - ultima_movimentacao > 3
            )::bigint,
            COUNT(*) FILTER (
                WHERE ultima_movimentacao IS NOT NULL
                AND data - ultima_movimentacao > 10
            )::bigint
        FROM jt_reconstrucao.sem_mov
        GROUP BY data
        ORDER BY data
        """
    )
    print("\nData | linhas | sem M | diferentes | 4+ gravado | 4+ A-M | 11+ A-M")
    t_linhas = t_faltantes = t_div = 0
    datas = 0
    for d, linhas, faltantes, diferentes, antigo, novo, onze in cur.fetchall():
        datas += 1
        t_linhas += linhas
        t_faltantes += faltantes
        t_div += diferentes
        print(
            f"{d} | {linhas:,} | {faltantes:,} | {diferentes:,} | "
            f"{antigo:,} | {novo:,} | {onze:,}"
        )
    print(
        f"TOTAL: {t_linhas:,} registros | {datas} dias | "
        f"{t_faltantes:,} sem M | {t_div:,} divergentes do calculo A-M"
    )
    print(
        "A comparacao e apenas de datas, nao inclui O (Exceed...) nem N "
        "(proxima parada)."
    )
    if t_faltantes:
        print(
            "ATENCAO: registros sem M nao possuem aging calculavel por A-M. "
            "A view nova retorna percentual NULL para a base-dia afetada."
        )
    if t_div:
        print(
            "ATENCAO: o aging_dias armazenado diverge em parte dos registros; "
            "a view corrigida nao usa esse campo."
        )
    return t_linhas


def sql_da_view():
    s = SQL_FILE.read_text(encoding="utf-8")
    inicio = s.find(f"CREATE OR REPLACE VIEW {VIEW_NAME} AS")
    if inicio < 0:
        raise RuntimeError(f"View nao encontrada em {SQL_FILE}")
    final = s.find(";", inicio)
    if final < 0:
        raise RuntimeError("SQL da view sem terminador.")
    stmt = s[inicio:final + 1]
    if ("data - ultima_movimentacao" not in stmt
            or "aging_dias >" in stmt):
        raise RuntimeError(
            "View nao contem o calculo A-M esperado, ou ainda usa aging antigo."
        )
    return stmt


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--aplicar", action="store_true",
        help="Atualiza SOMENTE a view de percentuais, sem editar remessas."
    )
    args = ap.parse_args()
    with conectar(args.aplicar) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            if cur.fetchone()[0] != "jt_indicadores":
                raise RuntimeError("Banco inesperado.")
            conferir(cur)
            if not args.aplicar:
                print(
                    "\nMODO LEITURA: nada alterado. Use --aplicar se "
                    "deseja corrigir a VIEW de percentuais."
                )
                return
            stmt = sql_da_view()
            cur.execute(stmt)
            cur.execute(
                "SELECT pg_get_viewdef(%s::regclass, true)",
                (VIEW_NAME,)
            )
            definicao = cur.fetchone()[0] or ""
            if "ultima_movimentacao" not in definicao:
                raise RuntimeError("View nao recebeu a expressao A-M.")
    print(
        "\nVIEW ATUALIZADA: nova previa usa DATA A - DATA M. "
        "Sem Mov/Retidos/Outlet armazenados permanecem intactos."
    )
    print(
        "Ainda nao e percentual oficial: conferir Gestao Orlean e "
        "arbitragens finalizadas."
    )


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        sys.exit(1)
