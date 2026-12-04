# -*- coding: utf-8 -*-
r"""Corrige APENAS o campo aging_dias divergente do Sem Mov no schema novo.

Regra acordada: aging_dias = max(0, Data A - Data M), em dias corridos.
N = Proxima parada; O = faixa "Exceed ..."; nenhuma das duas entra no aging.

PREVIA, somente SELECT:
    .\.venv\Scripts\python.exe .\corrigir_aging_armazenado.py

APLICACAO CONTROLADA: exige contagem exata da previa, faz BACKUP por remessa
em jt_reconstrucao.historico_correcao_aging, atualiza no mesmo COMMIT e
verifica que nao restam divergencias.
    .\.venv\Scripts\python.exe .\corrigir_aging_armazenado.py --aplicar --esperado 5119

NAO abre XLSX, NAO toca em public.*, Retidos, Outlet nem Gestao.
"""
from __future__ import annotations

import argparse
from collections import Counter
import getpass
import os
import sys
from uuid import uuid4

import psycopg


SCHEMA = "jt_reconstrucao"
TABELA = "jt_reconstrucao.sem_mov"
HIST = "jt_reconstrucao.historico_correcao_aging"
FILTRO = """
ultima_movimentacao IS NOT NULL
AND aging_dias IS DISTINCT FROM GREATEST(0, data - ultima_movimentacao)
"""

CREATE_HIST = """
CREATE TABLE IF NOT EXISTS jt_reconstrucao.historico_correcao_aging (
    lote_uuid UUID NOT NULL,
    data DATE NOT NULL,
    remessa TEXT NOT NULL,
    aging_antes INTEGER,
    origem_antes TEXT,
    aging_depois INTEGER NOT NULL,
    ultima_movimentacao DATE NOT NULL,
    arquivo_origem TEXT,
    corrigido_em TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (lote_uuid, data, remessa)
)
"""


def conectar(leitura=True):
    host = os.getenv("JT_DB_HOST", "192.168.56.10")
    db = os.getenv("JT_DB_NAME", "jt_indicadores")
    usuario = os.getenv("JT_DB_USER", "jt_app")
    senha = os.getenv("JT_DB_PASSWORD") or getpass.getpass(
        f"Senha PostgreSQL de {usuario}@{host}/{db}: "
    )
    opts = ("-c default_transaction_read_only=on -c statement_timeout=0"
            if leitura else "-c statement_timeout=0")
    return psycopg.connect(
        host=host,
        port=int(os.getenv("JT_DB_PORT", "5432")),
        dbname=db, user=usuario, password=senha,
        connect_timeout=12, options=opts,
    )


def contagem(cur):
    cur.execute(
        f"""SELECT
            COUNT(*)::bigint AS total,
            COUNT(*) FILTER (WHERE ultima_movimentacao IS NULL)::bigint AS sem_M,
            COUNT(*) FILTER (WHERE {FILTRO})::bigint AS divergentes,
            COUNT(*) FILTER (WHERE aging_dias >= 4)::bigint AS quatro_antes,
            COUNT(*) FILTER (
                WHERE ultima_movimentacao IS NOT NULL
                AND (data - ultima_movimentacao) >= 4
            )::bigint AS quatro_correto
          FROM {TABELA}"""
    )
    return tuple(int(x) for x in cur.fetchone())


def imprimir(totais):
    total, sem_m, divergentes, antigo_4, correto_4 = totais
    print(
        f"REGISTROS: {total:,} | sem M: {sem_m:,} | "
        f"aging divergente: {divergentes:,}"
    )
    print(
        f"SEM MOV 4+ | gravado: {antigo_4:,} | "
        f"correto A-M: {correto_4:,} | "
        f"diferenca liquida: {correto_4 - antigo_4:+,}"
    )


def aplicar(esperado):
    lote = uuid4()
    with conectar(leitura=False) as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SELECT current_database()")
                banco = cur.fetchone()[0]
                if banco != "jt_indicadores":
                    raise RuntimeError(f"Banco diferente: {banco}. Nada alterado.")
                # Permite SELECT de outros clientes, mas bloqueia gravacoes
                # concorrentes enquanto confere/corrige o mesmo conjunto.
                cur.execute(
                    "LOCK TABLE jt_reconstrucao.sem_mov "
                    "IN SHARE ROW EXCLUSIVE MODE"
                )
                antes = contagem(cur)
                imprimir(antes)
                if antes[1] != 0:
                    raise RuntimeError(
                        f"Ha {antes[1]} remessas sem M. "
                        "Corrigir origem antes de aplicar."
                    )
                if antes[2] != esperado:
                    raise RuntimeError(
                        f"DIVERGENCIA: esperado={esperado:,}, "
                        f"encontrado={antes[2]:,}. ROLLBACK, nada alterado."
                    )
                if esperado == 0:
                    print("SEM DIVERGENCIAS. Nenhum UPDATE necessario.")
                    return
                cur.execute(CREATE_HIST)
                cur.execute(
                    f"""
                    INSERT INTO {HIST} (
                        lote_uuid, data, remessa, aging_antes, origem_antes,
                        aging_depois, ultima_movimentacao, arquivo_origem
                    )
                    SELECT %s::uuid, data, remessa, aging_dias, aging_origem,
                           GREATEST(0, data - ultima_movimentacao),
                           ultima_movimentacao, arquivo_origem
                      FROM {TABELA}
                     WHERE {FILTRO}
                    """, (lote,)
                )
                guardados = cur.rowcount
                if guardados != esperado:
                    raise RuntimeError(
                        f"Backup incompleto: {guardados} de {esperado}. "
                        "ROLLBACK."
                    )
                cur.execute(
                    f"""
                    UPDATE {TABELA} AS s
                       SET aging_dias = h.aging_depois,
                           aging_origem =
                               'A-M corrigido (N=proxima parada, O=faixa JMS)'
                      FROM {HIST} AS h
                     WHERE h.lote_uuid = %s
                       AND h.data = s.data
                       AND h.remessa = s.remessa
                       AND h.ultima_movimentacao = s.ultima_movimentacao
                       AND s.aging_dias IS NOT DISTINCT FROM h.aging_antes
                    """, (lote,)
                )
                atualizados = cur.rowcount
                if atualizados != esperado:
                    raise RuntimeError(
                        f"Atualizados {atualizados} de {esperado}; ROLLBACK."
                    )
                depois = contagem(cur)
                imprimir(depois)
                if depois[2] != 0:
                    raise RuntimeError(
                        f"Ainda restam {depois[2]} divergencias. ROLLBACK."
                    )
                if depois[0] != antes[0]:
                    raise RuntimeError(
                        "Total de registros mudou na correcao. ROLLBACK."
                    )
                if depois[4] != depois[3]:
                    raise RuntimeError(
                        "Contagem 4+ nao corresponde ao A-M. ROLLBACK."
                    )
                print(f"BACKUP: {HIST}, lote_uuid={lote}", flush=True)
    print(
        f"COMMIT OK: {esperado:,} valores de aging corrigidos "
        "exclusivamente em jt_reconstrucao.sem_mov."
    )
    print(
        "Nao reimportou planilhas nem alterou Retidos, Outlet, "
        "Gestao ou tabelas public.*."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--aplicar", action="store_true",
        help="Faz backup e corrige somente os registros divergentes."
    )
    parser.add_argument(
        "--esperado", type=int,
        help="Contagem exata de linhas divergentes, OBRIGATORIA com --aplicar."
    )
    args = parser.parse_args()
    if args.aplicar:
        if args.esperado is None or args.esperado < 0:
            parser.error("--aplicar exige --esperado com numero nao negativo")
        aplicar(args.esperado)
    else:
        with conectar(leitura=True) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT current_database()")
                if cur.fetchone()[0] != "jt_indicadores":
                    raise RuntimeError("Banco inesperado.")
                imprimir(contagem(cur))
        print("MODO SOMENTE LEITURA. Nenhum dado alterado.")


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print(f"ERRO: {exc}", file=sys.stderr, flush=True)
        sys.exit(1)
