# -*- coding: utf-8 -*-
r"""Inicializa SEM MOV e RETIDOS do ZERO em tabelas novas (sem colunas).

Nao apaga nem altera public.sem_mov_retidos_detalhe, Outlet ou outras fontes.
Nao reaproveita mapeamentos antigos. As tabelas ficam no schema
jt_reconstrucao, aguardando a definicao do novo layout.

Uso:
  .\.venv\Scripts\python.exe .\iniciar_estrutura_zero.py
  .\.venv\Scripts\python.exe .\iniciar_estrutura_zero.py --aplicar
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys

import psycopg


SQL = """
CREATE SCHEMA IF NOT EXISTS jt_reconstrucao;
CREATE TABLE IF NOT EXISTS jt_reconstrucao.sem_mov ();
CREATE TABLE IF NOT EXISTS jt_reconstrucao.retidos ();
COMMENT ON TABLE jt_reconstrucao.sem_mov IS
    'Nova estrutura Sem Mov — sem colunas ou regras herdadas.';
COMMENT ON TABLE jt_reconstrucao.retidos IS
    'Nova estrutura Retidos — sem colunas ou regras herdadas.';
"""

VERIFICACAO = """
SELECT c.relname AS tabela, COUNT(a.attname)::int AS colunas
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_attribute a
  ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE n.nspname = 'jt_reconstrucao'
  AND c.relname IN ('sem_mov','retidos')
  AND c.relkind = 'r'
GROUP BY c.relname
ORDER BY c.relname
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--aplicar", action="store_true",
        help="Cria apenas duas tabelas novas sem colunas; nao apaga historico.",
    )
    args = ap.parse_args()

    host = os.getenv("JT_DB_HOST", "192.168.56.10")
    port = int(os.getenv("JT_DB_PORT", "5432"))
    db = os.getenv("JT_DB_NAME", "jt_indicadores")
    user = os.getenv("JT_DB_USER", "jt_app")
    senha = os.getenv("JT_DB_PASSWORD") or getpass.getpass(
        f"Senha PostgreSQL de {user}@{host}/{db}: "
    )

    with psycopg.connect(
        host=host, port=port, dbname=db, user=user,
        password=senha, connect_timeout=12,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            encontrado = cur.fetchone()[0]
            if encontrado != "jt_indicadores":
                raise RuntimeError(
                    f"Banco inesperado {encontrado}; nao prosseguir."
                )
            print("BANCO:", encontrado)
            print("OBJETIVO: Sem Mov e Retidos novos, zero colunas.")
            if args.aplicar:
                cur.execute(SQL)
                print("TABELAS NOVAS CRIADAS/VERIFICADAS.")
            else:
                print("PREVIA. Nada foi criado ou apagado.")
            cur.execute(VERIFICACAO)
            rows = cur.fetchall()
            for tabela, colunas in rows:
                print(f"  jt_reconstrucao.{tabela}: {colunas} coluna(s)")
                if args.aplicar and colunas != 0:
                    raise RuntimeError(
                        f"A tabela nova {tabela} ja possui {colunas} "
                        "colunas; nao alterei o schema existente."
                    )
            if args.aplicar and len(rows) != 2:
                raise RuntimeError(
                    "As duas tabelas novas nao apareceram apos CREATE."
                )
            if args.aplicar:
                conn.commit()
                print("CONCLUIDO: estruturas novas vazias.")
                print("LEGADO/OUTLET/RETIDOS ATUAIS PRESERVADOS.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("ERRO:", exc, file=sys.stderr)
        sys.exit(1)
