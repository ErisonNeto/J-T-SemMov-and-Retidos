# -*- coding: utf-8 -*-
r"""Auditoria SOMENTE LEITURA da coluna de Aging do Sem Mov ja importado.

Diferencia layout original JMS:
  A = Data, M = Horario ultima operacao, N = Proxima parada, O = Aging.
Nao abre XLSX nem atualiza os 4.447.710 registros no PostgreSQL.

Uso no PC J&T:
  .\.venv\Scripts\python.exe .\diagnosticar_aging_sem_mov.py
"""
from __future__ import annotations

from collections import Counter
from datetime import date
import getpass
import os
import re
import sys

import psycopg


def conectar():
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
        options="-c default_transaction_read_only=on -c statement_timeout=0",
    )


def calculo(dia, ultimo):
    return max(0, (dia - ultimo).days) if dia is not None and ultimo is not None else None


def main():
    print("DIAGNOSTICO DE AGING - SOMENTE SELECT (SEM XLSX, SEM UPDATE).", flush=True)
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            banco = cur.fetchone()[0]
            if banco != "jt_indicadores":
                raise RuntimeError(f"Banco inesperado: {banco}")

            # Contagem nacional de TODAS as origens (uma unica leitura).
            cur.execute("""
                SELECT COALESCE(aging_origem, '<null>') AS origem,
                       COUNT(*)::bigint AS quantidade,
                       COUNT(*) FILTER (
                           WHERE ultima_movimentacao IS NOT NULL
                             AND aging_dias IS NOT NULL
                             AND aging_dias <> GREATEST(
                                 0, data - ultima_movimentacao
                             )
                       )::bigint AS diferente_de_A_menos_M
                FROM jt_reconstrucao.sem_mov
                GROUP BY COALESCE(aging_origem, '<null>')
                ORDER BY quantidade DESC
            """)
            grupos = cur.fetchall()
            print("\nORIGENS DOS 4,4 MILHOES DE REGISTROS:")
            diferencas = 0
            for origem, quantidade, divergentes in grupos:
                diferencas += divergentes
                print(
                    f"  {origem}: {quantidade:,} remessas-dia | "
                    f"aging divergente de A-M: {divergentes:,}"
                )

            # Amostra de blocos do banco: NAO le os 4,4M JSONs ao cliente.
            cur.execute("""
                SELECT data, ultima_movimentacao, aging_dias,
                       aging_origem,
                       dados_originais ->> 'N' AS proxima_parada,
                       dados_originais ->> 'O' AS aging_jms,
                       remessa
                FROM jt_reconstrucao.sem_mov
                TABLESAMPLE SYSTEM (0.4) REPEATABLE (20261204)
            """)
            amostra = cur.fetchall()

    faixas = Counter()
    paradas = Counter()
    exemplos_diferentes = []
    exemplos_sem_m = []
    n_com_digitos = Counter()
    dif_4 = 0
    dif_11 = 0
    sem_O = 0
    for dia, ultima, armazenado, origem, proxima, origem_aging, remessa in amostra:
        exato = calculo(dia, ultima)
        paradas[str(proxima or "")] += 1
        faixa = str(origem_aging or "")
        faixas[faixa] += 1
        if not faixa:
            sem_O += 1
        if re.search(r"\d",str(proxima or "")):
            n_com_digitos[str(proxima)] += 1
        if exato is None:
            if len(exemplos_sem_m)<5:
                exemplos_sem_m.append((str(dia),str(remessa),str(proxima),str(origem_aging)))
            continue
        if armazenado is not None and int(armazenado) != exato:
            if len(exemplos_diferentes)<15:
                exemplos_diferentes.append(
                    (str(dia),str(remessa),str(proxima),str(origem_aging),
                     int(armazenado),exato,str(origem))
                )
            if (int(armazenado)>=4)!=(exato>=4):
                dif_4 += 1
            if (int(armazenado)>=11)!=(exato>=11):
                dif_11 += 1

    print(f"\nAMOSTRA DIRETAMENTE DO POSTGRESQL: {len(amostra):,} registros")
    print(f"  Coluna N (proxima parada) com digitos: {sum(n_com_digitos.values()):,}")
    print(f"  Coluna O (Aging JMS) vazia: {sem_O:,}")
    print(f"  Limiar 4+ diferente de A-M na amostra: {dif_4:,}")
    print(f"  Limiar 11+ diferente de A-M na amostra: {dif_11:,}")
    print("  Principais valores de N:",paradas.most_common(12))
    print("  Principais faixas de O:",faixas.most_common(12))
    if n_com_digitos:
        print("  N com codigo numerico:",n_com_digitos.most_common(12))
    if exemplos_diferentes:
        print("\nEXEMPLOS DE AGING DIVERGENTE (dia,remessa,N,O,gravado,A-M,origem):")
        for x in exemplos_diferentes:
            print("  ",x)
    if exemplos_sem_m:
        print("\nEXEMPLOS SEM DATA M:",exemplos_sem_m)
    print("\nCONCLUSAO:")
    if diferencas:
        print(
            f"  BLOQUEIO: {diferencas:,} registros divergem de A-M. "
            "Verificar antes de usar percentuais (nao atualizei nada)."
        )
    else:
        print(
            "  A aging_dias do banco coincide com A-M nos registros "
            "que possuem data M. Ainda validar faixas O, gestao e arbitragem."
        )
    print("  Nenhum Excel relido; nenhum registro modificado.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERRO DIAGNOSTICO: {exc}",file=sys.stderr)
        sys.exit(1)
