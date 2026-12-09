# -*- coding: utf-8 -*-
r"""Testa os NUMERADORES SEM MOV / RETIDOS na VM, sem usar o Outlet.

Executar no clone:
    .\.venv\Scripts\python.exe .\verificar_integridade_remessas.py

Consulta SOMENTE SELECT no PostgreSQL (nao le XLSX, nao altera o banco).
Numeros de pacotes: COUNT(*) = remessas-dia; COUNT(DISTINCT remessa)
= pacotes unicos em todo o periodo. SUM(pedidos) = peso da coluna C/B JMS,
e nao substitui a contagem de pacotes.
Nao homologa sozinho as datas de Retidos nem a regra de exclusao de
expedicao/extravio do "Historico > Resumo da qualidade".
"""
from __future__ import annotations

import sys
import re
from preparar_fonte_painel import conectar

VIEW = "jt_reconstrucao.painel_detalhe_v1"


def interpretar_retencao_x(valor):
    """Interpreta SOMENTE valores de dias EXPLICITOS do campo X do JMS.

    Jamais confundir duracao da retencao com dias apos a data prevista (N).
    Valores compostos, faixas e textos incertos ficam sem interpretacao.
    """
    texto = str(valor or "").strip()
    if not texto:
        return None
    achou = re.fullmatch(
        r"(\\d+)\\s*(?:天滞留|天|dias?|days?|d)?",
        texto, flags=re.IGNORECASE,
    )
    return int(achou.group(1)) if achou else None


def amostrar_tempo_retencao(cur, limite=20000):
    """Compara X e atraso N no conjunto bruto, sem eleger regra oficial."""
    cur.execute(
        "SELECT dados_originais->>'X', atraso_dias "
        "FROM jt_reconstrucao.retidos "
        "WHERE dados_originais ? 'X' "
        "ORDER BY data DESC, remessa LIMIT %s", (limite,)
    )
    lidos = reconhecidos = divergentes = x3 = x4 = n3 = n4 = 0
    for valor_x, atraso_n in cur.fetchall():
        lidos += 1
        dias_x = interpretar_retencao_x(valor_x)
        if dias_x is None:
            continue
        reconhecidos += 1
        atraso_n = int(atraso_n or 0)
        divergentes += int(dias_x != atraso_n)
        x3 += int(dias_x >= 3)
        x4 += int(dias_x >= 4)
        n3 += int(atraso_n >= 3)
        n4 += int(atraso_n >= 4)
    print("AMOSTRA RETIDOS (campo X vs atraso desde prevista N): "
          f"{reconhecidos:,}/{lidos:,} formatos X explicitos reconhecidos.")
    print(f"  Dias X diferentes do atraso N: {divergentes:,} "
          f"de {reconhecidos:,} registros analisaveis.")
    print(f"  3+ dias: retencao X={x3:,}; atraso N={n3:,}.")
    print(f"  4+ dias: retencao X={x4:,}; atraso N={n4:,}.")
    print("  AMOSTRA DIAGNOSTICA, NAO KPI: validar no JMS qual campo "
          "representa o 'retido' operacional antes de calcular como oficial.")
    return {
        "lidos": lidos, "interpretados": reconhecidos,
        "divergentes": divergentes, "x3": x3, "x4": x4,
        "n3": n3, "n4": n4,
    }


def obter(cur, sql):
    cur.execute(sql)
    return cur.fetchone()


def garantir(nome, qtd):
    if int(qtd or 0):
        raise RuntimeError(f"{nome}: {qtd:,} inconsistencias. Nao homologar.")


def verificar(cur):
    nome_banco = obter(cur, "SELECT current_database()")[0]
    if nome_banco != "jt_indicadores":
        raise RuntimeError("Banco inesperado; bloqueado.")

    print("== 1. Integridade das FONTES BRUTAS ==")
    sem_mov = obter(cur, """
      SELECT COUNT(*)::bigint,
        COUNT(*) FILTER (WHERE ultima_movimentacao IS NULL)::bigint,
        COUNT(*) FILTER (WHERE ultima_movimentacao > data)::bigint,
        COUNT(*) FILTER (
          WHERE aging_dias IS DISTINCT FROM
            (data - ultima_movimentacao)
        )::bigint
      FROM jt_reconstrucao.sem_mov
    """)
    linhas, sem_m, futura, aging_diferente = sem_mov
    print(f"SEM MOV: {linhas:,} snapshots | M ausente={sem_m:,} | "
          f"M futura={futura:,} | aging A-M divergente={aging_diferente:,}")
    garantir("SEM MOV data M posterior a A", futura)
    garantir("SEM MOV aging A-M divergente", aging_diferente)
    # Nao forcar M ausente = zero dias: registro sem M permanece fora
    # de cortes numericos enquanto o JMS nao esclarecer a movimentacao.

    retidos = obter(cur, """
      SELECT COUNT(*)::bigint,
        COUNT(*) FILTER (WHERE prevista_entrega IS NULL)::bigint,
        COUNT(*) FILTER (WHERE atraso_dias IS DISTINCT FROM
             GREATEST(0, (data - prevista_entrega)))::bigint,
        COUNT(DISTINCT data)::bigint,
        COUNT(DISTINCT arquivo_origem)::bigint
      FROM jt_reconstrucao.retidos
    """)
    linhas, sem_n, divergente, datas, arquivos = retidos
    print(f"RETIDOS: {linhas:,} snapshots | N ausente={sem_n:,} | "
          f"atraso A-N divergente={divergente:,} | {datas} dias | "
          f"{arquivos} arquivos")
    garantir("RETIDOS data prevista N ausente", sem_n)
    garantir("RETIDOS atraso pela data prevista divergente", divergente)
    print("ATENCAO: as datas de snapshot dos arquivos Retidos foram "
          "associadas por ordem. Conferir no JMS antes de considerar oficial.")

    print("\n== 2. Pacotes vs. PEDIDOS da planilha (nao confundir) ==")
    cur.execute(f"""
      SELECT indicador,
             COUNT(*)::bigint AS remessas_dia,
             COUNT(DISTINCT remessa)::bigint AS unicas_periodo,
             COALESCE(SUM(pedidos),0)::bigint AS pedidos_ponderados,
             COUNT(*) FILTER (WHERE aging_valor >= 4)::bigint AS remessas_dia_4,
             COUNT(DISTINCT remessa) FILTER
                (WHERE aging_valor >= 4)::bigint AS unicas_4,
             COALESCE(SUM(pedidos) FILTER
                (WHERE aging_valor >= 4),0)::bigint AS pedidos_4,
             COUNT(*) FILTER (WHERE aging_valor >= 11)::bigint AS remessas_dia_11
      FROM {VIEW} GROUP BY indicador ORDER BY indicador
    """)
    resultados = {}
    for ind, remessa_dia, unicas, pedidos, dia4, unicas4, pedidos4, dia11 in cur.fetchall():
        resultados[ind] = (remessa_dia, unicas, pedidos, dia4, unicas4, pedidos4, dia11)
        print(f"{ind}: remessas-dia={remessa_dia:,} | unicas periodo={unicas:,} "
              f"| pedidos JMS={pedidos:,}")
        print(f"  Aging 4+: remessas-dia={dia4:,}, unicas={unicas4:,}, "
              f"pedidos JMS={pedidos4:,}; Aging 11+ remessas-dia={dia11:,}")
        if not (0 <= unicas4 <= dia4 <= remessa_dia and
                0 <= unicas <= remessa_dia):
            raise RuntimeError(f"{ind}: invariantes de contagem de remessas violadas.")
    if set(resultados) != {"sem_mov", "retidos"}:
        raise RuntimeError("Fonte materializada incompleta: falta um indicador.")

    duplicado = obter(cur, f"""
      SELECT indicador, data, remessa
        FROM {VIEW}
       GROUP BY indicador, data, remessa
      HAVING COUNT(*) > 1 LIMIT 1
    """)
    if duplicado is not None:
        raise RuntimeError(f"Remessa duplicada no mesmo dia/indicador: {duplicado}.")
    print("Unicidade no snapshot diario: OK.")

    print("\n== 3. Regras operacionais NAO confirmadas pela fonte ==")
    exp = obter(cur, f"""
      SELECT COUNT(*)::bigint, COALESCE(SUM(v.pedidos),0)::bigint
        FROM {VIEW} AS v
        JOIN jt_reconstrucao.sem_mov AS s
          ON s.data = v.data AND s.remessa = v.remessa
       WHERE v.indicador='sem_mov'
         AND COALESCE(s.ultima_operacao,'') ~* 'expedi'
    """)
    print(f"SEM MOV ainda incluindo ultima operacao de expedicao: "
          f"{exp[0]:,} remessas-dia / {exp[1]:,} pedidos JMS.")
    print("Rafael informou que expedicao e extravios devem ser "
          "desconsiderados no Historico/Resumo da qualidade; nao "
          "modificar o recorte sem confrontar as fontes JMS.")
    amostrar_tempo_retencao(cur)
    print("RETIDOS: politica de 3+ dias informada por Rafael; "
          "o painel atual usa 4+ dias apos a data prevista. "
          "Nao sao necessariamente a mesma medida.")
    print("Integridade aritmetica verificada; correspondencia com "
          "os KPIs oficiais ainda NAO homologada.")
    return resultados


def main():
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            verificar(cur)
    print("AUDITORIA SOMENTE LEITURA FINALIZADA. ZERO ALTERACOES NO BANCO.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"ERRO: {e}", file=sys.stderr, flush=True)
        sys.exit(1)
