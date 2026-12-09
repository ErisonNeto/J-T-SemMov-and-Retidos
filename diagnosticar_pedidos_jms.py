# -*- coding: utf-8 -*-
r"""Audita em somente-leitura os 24.380 pesos JMS invalidos na fonte Orlean.

Execute no computador da J&T (nao usa XLSX, nao modifica tabelas):
  .\.venv\Scripts\python.exe .\diagnosticar_pedidos_jms.py

IMPORTANTE: Nao substitui automaticamente 0 ou vazio por 1.
"""
from __future__ import annotations

from pathlib import Path
from collections import Counter
import csv
import sys

from preparar_fonte_painel import SQL, conectar, validar_tabelas

PASTA = Path(__file__).resolve().parent / "dados" / "auditoria_do_zero"


def query_fonte():
    """Reutiliza o SQL REAL da view, sem criar nenhum objeto."""
    texto = SQL.read_text(encoding="utf-8")
    inicio = texto.index("WITH gestao_origem AS (")
    fim = texto.index("\nWITH NO DATA;", inicio)
    return texto[inicio:fim].strip()


def relatorio(cur):
    # Mesma fonte Orlean filtrada por Gestao e arbitragens do painel.
    sql = f"""
        SELECT indicador, data::text AS data,
               COUNT(*)::bigint AS linhas,
               COUNT(*) FILTER (WHERE pedidos IS NULL)::bigint AS sem_numero,
               COUNT(*) FILTER (WHERE pedidos = 0)::bigint AS zero,
               COUNT(*) FILTER (WHERE pedidos > 0)::bigint AS positivos,
               COALESCE(SUM(pedidos) FILTER (WHERE pedidos > 0),0)::bigint AS
                   soma_positivos
        FROM ({query_fonte()}) AS painel
        GROUP BY indicador, data
        ORDER BY indicador, data
    """
    cur.execute(sql)
    rows = cur.fetchall()
    if not rows:
        raise RuntimeError("Consulta vazia; interrompido.")
    cab = ("indicador", "data", "linhas", "sem_numero", "zero",
           "positivos", "soma_positivos")
    PASTA.mkdir(parents=True, exist_ok=True)
    destino = PASTA / "diagnostico_pedidos_reconstrucao.csv"
    with destino.open("w", newline="", encoding="utf-8-sig") as arq:
        gravador = csv.writer(arq, delimiter=";")
        gravador.writerow(cab)
        gravador.writerows(rows)

    erros = Counter()
    print("INDICADOR | DATA | LINHAS | AUSENTES/INVALIDOS | ZERO | POSITIVOS | SOMA PEDIDOS")
    for indicador, dia, linhas, ausentes, zeros, positivos, pedidos in rows:
        print(f"{indicador:7} {dia} | {linhas:9,d} | {ausentes:8,d} |"
              f" {zeros:6,d} | {positivos:9,d} | {pedidos:10,d}")
        erros[indicador] += ausentes + zeros
    print("TOTAIS NA REGIONAL:", dict(erros))
    print("CSV:", destino)

    # Frequencias de valores brutos. Nunca imprime numero de remessa ou dados pessoais.
    print("\nVALORES ORIGINAIS FORA DO PADRAO (AMOSTRA NACIONAL POR FREQUENCIA):")
    for ind, tabela, col in [
        ("sem_mov", "jt_reconstrucao.sem_mov", "C"),
        ("retidos", "jt_reconstrucao.retidos", "B"),
    ]:
        cur.execute(f"""
            SELECT CASE
                     WHEN dados_originais->>%s IS NULL THEN '<COLUNA AUSENTE>'
                     WHEN BTRIM(dados_originais->>%s) = '' THEN '<VAZIO>'
                     ELSE LEFT(BTRIM(dados_originais->>%s), 60)
                   END AS valor,
                   COUNT(*)::bigint AS quant
            FROM {tabela}
            WHERE COALESCE(BTRIM(dados_originais->>%s), '') = ''
               OR COALESCE(BTRIM(dados_originais->>%s), '') !~
                         '^[0-9]+([.,]0+)?$'
               OR COALESCE(BTRIM(dados_originais->>%s), '') ~
                         '^0+([.,]0+)?$'
            GROUP BY 1
            ORDER BY quant DESC
            LIMIT 12
        """, (col, col, col, col, col, col))
        print(f"  {ind} coluna {col}:")
        for valor, qtd in cur.fetchall():
            print(f"    {valor!r}: {qtd:,} linhas")

    print("\nSOMENTE SELECT. NADA PUBLICADO OU CORRIGIDO AUTOMATICAMENTE.")


if __name__ == "__main__":
    try:
        with conectar() as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            with conn.cursor() as cur:
                validar_tabelas(cur)
                relatorio(cur)
    except Exception as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        sys.exit(1)
