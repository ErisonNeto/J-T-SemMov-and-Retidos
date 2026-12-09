# -*- coding: utf-8 -*-
r"""Auditoria operacional SEM MOV/RETIDOS: SOMENTE SELECT, SEM Outlet.

Executar no PC/VM com acesso ao PostgreSQL da J&T:
    .\.venv\Scripts\python.exe .\auditar_criterios_operacionais.py

A consulta de Retidos compara dois conceitos DISTINTOS:
  - X = tempo de retencao em dias corridos, quando vier explicitamente
        expresso na planilha JMS.
  - N = dias de atraso apos data PREVISTA de entrega.
A data do snapshot de Retidos ainda precisa ser confirmada pelo JMS.
Este script NAO redefine a meta oficial, NAO altera a view e NAO faz deploy.
"""
from __future__ import annotations

import sys
from preparar_fonte_painel import conectar

RETIDOS_X_VS_N_SQL = """
WITH fonte AS (
    SELECT data, remessa, atraso_dias,
           BTRIM(COALESCE(dados_originais->>'X', '')) AS x_original
    FROM jt_reconstrucao.retidos
), interpretados AS (
    SELECT data, remessa, atraso_dias, x_original,
           CASE WHEN x_original ~* '^[0-9]{1,4}[[:space:]]*(天滞留|天|dias?|days?|d)?$'
                THEN SUBSTRING(x_original FROM '^[0-9]{1,4}')::integer
                ELSE NULL END AS dias_retencao_x
    FROM fonte
)
SELECT data::text AS data,
       COUNT(*)::bigint AS remessas_dia,
       COUNT(DISTINCT remessa)::bigint AS remessas_unicas_dia,
       COUNT(*) FILTER (WHERE dias_retencao_x IS NOT NULL)::bigint AS x_interpretaveis,
       COUNT(*) FILTER (WHERE dias_retencao_x IS NULL)::bigint AS x_nao_interpretaveis,
       COUNT(*) FILTER (WHERE dias_retencao_x >= 3)::bigint AS retencao_x_3mais,
       COUNT(*) FILTER (WHERE dias_retencao_x >= 4)::bigint AS retencao_x_4mais,
       COUNT(*) FILTER (WHERE atraso_dias >= 3)::bigint AS atraso_n_3mais,
       COUNT(*) FILTER (WHERE atraso_dias >= 4)::bigint AS atraso_n_4mais,
       COUNT(*) FILTER (
          WHERE dias_retencao_x IS NOT NULL
            AND dias_retencao_x <> atraso_dias
       )::bigint AS x_diferente_n,
       COUNT(*) FILTER (
          WHERE dias_retencao_x IS NOT NULL
            AND (dias_retencao_x >= 3) <> (atraso_dias >= 3)
       )::bigint AS limiar_3_diferente,
       COUNT(*) FILTER (
          WHERE dias_retencao_x IS NOT NULL
            AND (dias_retencao_x >= 4) <> (atraso_dias >= 4)
       )::bigint AS limiar_4_diferente
FROM interpretados
GROUP BY data ORDER BY data
"""

SEM_MOV_FAIXAS_SQL = """
SELECT COALESCE(NULLIF(BTRIM(s.dados_originais->>'O'),''), '(vazio)') AS faixa_o,
       COUNT(*)::bigint AS remessas_dia,
       MIN(s.aging_dias)::integer AS menor_aging_a_m,
       MAX(s.aging_dias)::integer AS maior_aging_a_m
FROM jt_reconstrucao.sem_mov s
GROUP BY 1
ORDER BY COUNT(*) DESC, faixa_o
LIMIT 20
"""

CONSISTENCIA_VIEW_SQL = """
SELECT indicador,
       COUNT(*)::bigint AS remessas_dia,
       COUNT(DISTINCT remessa)::bigint AS unicos_todo_periodo,
       COALESCE(SUM(pedidos),0)::bigint AS pedidos_ponderados,
       COUNT(*) FILTER (WHERE aging_valor >= 3)::bigint AS remessas_dia_3mais,
       COUNT(*) FILTER (WHERE aging_valor >= 4)::bigint AS remessas_dia_4mais,
       COUNT(*) FILTER (WHERE aging_valor >= 11)::bigint AS remessas_dia_11mais,
       COUNT(*) FILTER (WHERE pedidos IS NULL OR pedidos < 0)::bigint AS invalidos
FROM jt_reconstrucao.painel_detalhe_v1
GROUP BY indicador ORDER BY indicador
"""


def auditoria(cur):
    cur.execute("SELECT current_database()")
    banco = cur.fetchone()[0]
    if banco != "jt_indicadores":
        raise RuntimeError(f"Banco inesperado ({banco}). Nenhuma alteracao.")

    print("\n=== SEM MOV: faixas oficiais O versus Aging calculado A-M ===")
    cur.execute(SEM_MOV_FAIXAS_SQL)
    sem_mov = cur.fetchall()
    for faixa, linhas, menor, maior in sem_mov:
        print(f"  {str(faixa)[:65]:65s}  remessas-dia={linhas:>9,} "
              f"  A-M entre {menor} e {maior} dias")
    if not sem_mov:
        raise RuntimeError("Fonte SEM MOV vazia.")

    print("\n=== RETIDOS: TEMPO RETIDO X versus atraso desde prevista N ===")
    cur.execute(RETIDOS_X_VS_N_SQL)
    retidos = cur.fetchall()
    if not retidos:
        raise RuntimeError("Fonte Retidos vazia.")
    totais = {"linhas": 0, "interpretaveis": 0, "x3": 0, "x4": 0,
              "n3": 0, "n4": 0, "divergentes": 0}
    for r in retidos:
        (data, linhas, unicos, validos, invalidos, x3, x4,
         n3, n4, diferenca, d3, d4) = r
        totais["linhas"] += linhas
        totais["interpretaveis"] += validos
        totais["x3"] += x3
        totais["x4"] += x4
        totais["n3"] += n3
        totais["n4"] += n4
        totais["divergentes"] += diferenca
        print(f"{data}: remessas={linhas:,} unicas={unicos:,} | "
              f"X interpretavel={validos:,}/{linhas:,} | "
              f"retencao X >=3={x3:,}, >=4={x4:,} | "
              f"atraso N >=3={n3:,}, >=4={n4:,} | "
              f"X diferente N={diferenca:,}, cortes divergentes={d3:,}/{d4:,}")
    print("TOTAIS RETIDOS (remessas-dia, nao pedidos ponderados): "
          f"linhas={totais['linhas']:,}; X interpretavel="
          f"{totais['interpretaveis']:,}; X >=3={totais['x3']:,}; "
          f"X >=4={totais['x4']:,}; N >=3={totais['n3']:,}; "
          f"N >=4={totais['n4']:,}; X difere de N="
          f"{totais['divergentes']:,}.")
    if totais["interpretaveis"] < totais["linhas"]:
        print("ALERTA: linhas com X ausente/ambiguo NAO sao zero dias; "
              "nao atribuir dias automaticamente.")

    print("\n=== VIEW: verificar remessas, distintos, pedidos e recorte ===")
    cur.execute(CONSISTENCIA_VIEW_SQL)
    for ind, linhas, unicos, pedidos, tres, quatro, onze, invalidos in cur.fetchall():
        print(f"{ind}: remessas-dia={linhas:,}, unicos periodo={unicos:,}, "
              f"pedidos ponderados={pedidos:,}, 3+={tres:,}, "
              f"4+={quatro:,}, 11+={onze:,}, invalidos={invalidos:,}")
        if invalidos or unicos > linhas:
            raise RuntimeError(f"{ind}: dados invalidos na view; nao homologar.")

    print("\nCONCLUSAO: diagnostico de regras, nao homologacao.")
    print("As datas dos 10 XLSX Retidos foram inferidas e precisam "
          "de comprovacao no JMS.")
    print("A view atual usa atraso N em Retidos; esta auditoria NAO "
          "a substituiu por retencao X.")
    print("Nao alterou o banco ou o Render.")


def main():
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            auditoria(cur)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERRO: {exc}", file=sys.stderr, flush=True)
        sys.exit(1)
