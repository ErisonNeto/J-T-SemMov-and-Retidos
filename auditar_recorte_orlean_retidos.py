# -*- coding: utf-8 -*-
r"""Compara a retencao X e o atraso N NO ESCOPO DE ORLEAN.

Somente SELECT. Nao altera PostgreSQL nem Render.
Uso: python auditar_recorte_orlean_retidos.py

O banco bruto tem mais de 300 mil registros de Retidos; o painel Orlean
atual usa ~60 mil apos Gestao/arbitragem. Estes universos NAO se misturam.
Retidos X=tempo real de retencao; N=data prevista para entrega. Ambos
sao medidos separadamente e apenas X candidato ao indicador operacional.
Datas dos snapshots historicos de Retidos continuam NAO confirmadas no JMS.
"""
from __future__ import annotations

import sys
from preparar_fonte_painel import conectar

RETIDOS_ORLEAN_SQL = """
WITH origem AS (
    SELECT v.data, v.remessa, v.pedidos, r.atraso_dias,
           BTRIM(COALESCE(r.dados_originais->>'X','')) AS texto_x
    FROM jt_reconstrucao.painel_detalhe_v1 v
    JOIN jt_reconstrucao.retidos r
      ON r.data = v.data AND r.remessa = v.remessa
    WHERE v.indicador='retidos'
), medidos AS (
    SELECT *, CASE
      WHEN texto_x ~* '^[0-9]{1,4}[[:space:]]*(天滞留|天|dias?|days?|d)?$'
      THEN SUBSTRING(texto_x FROM '^[0-9]{1,4}')::int
      ELSE NULL END AS dias_x
    FROM origem
)
SELECT data::text,
       COUNT(*)::bigint AS remessas_dia,
       COUNT(DISTINCT remessa)::bigint AS unicas_dia,
       COUNT(*) FILTER (WHERE dias_x IS NULL)::bigint AS sem_x,
       COUNT(*) FILTER (WHERE dias_x >= 3)::bigint AS x_3,
       COUNT(*) FILTER (WHERE dias_x >= 4)::bigint AS x_4,
       COUNT(*) FILTER (WHERE atraso_dias >= 3)::bigint AS n_3,
       COUNT(*) FILTER (WHERE atraso_dias >= 4)::bigint AS n_4,
       COALESCE(SUM(pedidos) FILTER (WHERE dias_x >= 3),0)::bigint AS pedidos_x_3,
       COALESCE(SUM(pedidos) FILTER (WHERE dias_x >= 4),0)::bigint AS pedidos_x_4,
       COALESCE(SUM(pedidos) FILTER (WHERE atraso_dias >= 4),0)::bigint AS pedidos_n_4
FROM medidos
GROUP BY data ORDER BY data
"""

RETIDOS_FORMATOS_X_SQL = """
WITH origem AS (
 SELECT BTRIM(COALESCE(dados_originais->>'X','')) AS texto_x
 FROM jt_reconstrucao.retidos
)
SELECT COALESCE(NULLIF(texto_x,''),'(vazio)') AS texto_x,
       COUNT(*)::bigint
FROM origem
WHERE texto_x !~* '^[0-9]{1,4}[[:space:]]*(天滞留|天|dias?|days?|d)?$'
GROUP BY 1 ORDER BY COUNT(*) DESC, 1 LIMIT 15
"""

SEM_MOV_AGING_O_SQL = """
SELECT COALESCE(NULLIF(BTRIM(s.dados_originais->>'O'),''),'(vazio)'),
       COUNT(*)::bigint,
       COUNT(*) FILTER (WHERE s.aging_dias >= 4)::bigint,
       COUNT(*) FILTER (WHERE s.aging_dias < 4)::bigint,
       COUNT(*) FILTER (WHERE s.aging_dias IS NULL)::bigint
FROM jt_reconstrucao.sem_mov s
GROUP BY 1 ORDER BY COUNT(*) DESC, 1 LIMIT 15
"""


def executar(cur):
    cur.execute("SELECT current_database()")
    if cur.fetchone()[0] != "jt_indicadores":
        raise RuntimeError("Banco diferente do jt_indicadores: BLOQUEADO.")
    print("=== RETIDOS ORLEAN (Gestao e arbitragens da view v1) ===")
    cur.execute(RETIDOS_ORLEAN_SQL)
    rows = cur.fetchall()
    if not rows:
        raise RuntimeError("Nenhum Retidos no recorte Orlean.")
    totais = [0] * 10
    for row in rows:
        data, linhas, unicas, sem_x, x3, x4, n3, n4, px3, px4, pn4 = row
        for i, valor in enumerate(row[1:]):
            totais[i] += valor
        print(
            f"{data}: remessas-dia={linhas:,}, unicas-dia={unicas:,}, "
            f"X indefinido={sem_x:,}; retencao X 3+={x3:,}, 4+={x4:,}; "
            f"atraso N 3+={n3:,}, 4+={n4:,}; "
            f"pedidos X 3+={px3:,}, X 4+={px4:,}, N 4+={pn4:,}"
        )
    labels = (
        "remessas-dia", "soma_unicas_diarias", "X_indefinido",
        "retencao_X_3mais", "retencao_X_4mais", "atraso_N_3mais",
        "atraso_N_4mais", "pedidos_X_3mais", "pedidos_X_4mais",
        "pedidos_N_4mais",
    )
    print("TOTAIS ORLEAN:", " | ".join(
        f"{label}={valor:,}" for label, valor in zip(labels, totais)
    ))
    print("NOTA: soma dos unicos diarios NAO equivale a unicos de todo o periodo.")
    if totais[0] != 60742:
        print("ATENCAO: total difere do snapshot de homologacao anterior "
              "(60.742 remessas-dia). Verificar carga/gestao.")

    print("\n=== FORMATOS X QUE O PARSER NAO CONSEGUE CLASSIFICAR ===")
    cur.execute(RETIDOS_FORMATOS_X_SQL)
    for valor, qtd in cur.fetchall():
        print(f"  {str(valor)[:76]!r}: {qtd:,} remessas-dia")

    print("\n=== SEM MOV: FAIXA O vs CORTE >=4 PELA DATA A-M ===")
    cur.execute(SEM_MOV_AGING_O_SQL)
    for faixa, total, maior, menor, vazio in cur.fetchall():
        print(f"{str(faixa)[:50]:50s} | total={total:,}, "
              f"A-M 4+={maior:,}, A-M <4={menor:,}, M ausente={vazio:,}")

    print("\nNENHUM KPI FOI ALTERADO. Ainda e necessario confirmar "
          "no JMS as datas reais de Retidos e a regra operacional.")
    return totais


def main():
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            executar(cur)
    print("CONSULTA SOMENTE LEITURA CONCLUIDA.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        sys.exit(1)
