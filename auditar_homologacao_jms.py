# -*- coding: utf-8 -*-
r"""Auditoria read-only de datas Retidos e numeradores/denominadores por base-dia.

Executar com o Python operacional, a partir do clone na branch de homologacao:
  & "$destino\.venv\Scripts\python.exe" ".\auditar_homologacao_jms.py"

Gera CSVs LOCAIS, nao modifica PostgreSQL, nao publica no Render.
Nao confirma sozinho a data operacional de Retidos no JMS.
"""
from __future__ import annotations

import csv
from collections import defaultdict
from datetime import datetime
from pathlib import Path
import re
import sys

from preparar_fonte_painel import conectar
from arquivos import _OVERRIDES_ORLEAN
from exclusoes import sc_excluido

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "dados" / "auditoria_do_zero"
INICIO, FIM = "2026-11-23", "2026-12-02"
ESPERADO = {"sem_mov": (716905, 902982, 84588),
            "retidos": (60742, 69556, 9160)}


def gravar(nome, cabecalho, linhas):
    OUT.mkdir(parents=True, exist_ok=True)
    destino = OUT / nome
    with destino.open("w", newline="", encoding="utf-8-sig") as arq:
        w = csv.writer(arq, delimiter=";")
        w.writerow(cabecalho)
        w.writerows(linhas)
    print("GERADO:", destino)
    return destino


def data_exportacao(nome):
    # O nome JMS inclui prefixo numerico (ex.: 33620020261203115326).
    # Lookahead permite datas iniciando DENTRO de outra sequencia numerica.
    candidatos = re.findall(r"(?=(20\d{12}))", nome)
    for x in reversed(candidatos):
        try:
            return datetime.strptime(x, "%Y%m%d%H%M%S").isoformat(sep=" ", timespec="seconds")
        except ValueError:
            continue
    return ""


def dimensao(cur):
    cur.execute("""
      SELECT base_codigo::text, base_nome::text, rm::text, sc::text, uf::text
      FROM public.jt_gestao_bases
    """)
    gestao = {}
    conflitos = set()
    for cod, nome, rm, sc, uf in cur.fetchall():
        cod = str(cod or "").strip()
        reg = {"base_nome": str(nome or "").strip(), "rm": str(rm or "").strip(),
               "sc": str(sc or "").strip(), "uf": str(uf or "").strip()}
        if not cod:
            continue
        if cod in gestao and gestao[cod] != reg:
            conflitos.add(cod)
        else:
            gestao[cod] = reg
    for cod in conflitos:
        gestao.pop(cod, None)
    for cod, reg in _OVERRIDES_ORLEAN.items():
        if cod in conflitos:
            raise RuntimeError(f"Gestao conflitante para override: {cod}")
        anterior = gestao.get(cod)
        if anterior and (
            "".join(anterior["base_nome"].upper().split()) !=
            "".join(reg["base_nome"].upper().split())
            or "ORLEAN" not in anterior["rm"].upper()
        ):
            raise RuntimeError(f"Gestao divergente para {cod}; revisar antes de continuar.")
        gestao[cod] = dict(reg)
    orlean = {
        cod: reg for cod, reg in gestao.items()
        if "ORLEAN" in reg["rm"].upper() and not sc_excluido(reg["sc"])
    }
    print(f"GESTAO: {len(orlean)} bases de Orlean; "
          f"{len(conflitos)} codigo(s) divergente(s) ignorados.")
    return orlean, conflitos


def manifest_retidos(cur):
    cur.execute("""
      SELECT arquivo_origem, MIN(data)::text, MAX(data)::text,
             COUNT(DISTINCT data)::integer, COUNT(*)::bigint
      FROM jt_reconstrucao.retidos
      GROUP BY arquivo_origem ORDER BY MIN(data), arquivo_origem
    """)
    arquivos = cur.fetchall()
    cur.execute("""
      SELECT arquivo, linhas_lidas, linhas_importadas
      FROM jt_reconstrucao.cargas WHERE indicador='retidos'
    """)
    cargas = {nome: (int(lidos), int(importados))
              for nome, lidos, importados in cur.fetchall()}
    # Preserve as observacoes que o usuario digitou na planilha em
    # execucoes anteriores: nunca apagar uma homologacao manual.
    anotacoes = {}
    arquivo_csv = OUT / "homologacao_datas_retidos.csv"
    if arquivo_csv.is_file():
        with arquivo_csv.open(newline="", encoding="utf-8-sig") as arq:
            for r in csv.DictReader(arq, delimiter=";"):
                anotacoes[r["arquivo_xlsx"]] = (
                    r.get("data_real_confirmada_no_jms", "").strip(),
                    r.get("evidencia_jms", "").strip(),
                )
    saida = []
    for nome, primeiro, ultimo, qtd_datas, linhas in arquivos:
        if qtd_datas != 1 or primeiro != ultimo:
            raise RuntimeError(f"Retidos {nome}: mais de uma data operacional na carga.")
        lidos, inseridos = cargas.get(nome, ("", ""))
        real, evidencia = anotacoes.get(nome, ("", ""))
        status = "PENDENTE_JMS"
        if real or evidencia:
            if not real or not evidencia:
                status = "CONFIRMACAO_INCOMPLETA"
            else:
                try:
                    datetime.strptime(real, "%Y-%m-%d")
                    status = ("DATA_DIVERGENTE_REVISAR_CARGA" if real != primeiro
                              else "DECLARADA_PARA_CONFERENCIA")
                except ValueError:
                    status = "DATA_INFORMADA_INVALIDA"
        saida.append([nome, primeiro, data_exportacao(nome), int(linhas),
                      lidos, inseridos, real, evidencia, status])
    if len(saida) != 10:
        raise RuntimeError(f"Esperados 10 arquivos Retidos; encontrados {len(saida)}.")
    gravar("homologacao_datas_retidos.csv",
           ["arquivo_xlsx", "data_atribuida_no_banco", "data_hora_exportacao_nome",
            "remessas_snapshot_importadas", "linhas_lidas_na_carga",
            "linhas_importadas_na_carga", "data_real_confirmada_no_jms",
            "evidencia_jms", "status"], saida)
    print("RETIDOS: as datas propostas NAO sao confirmadas pela exportacao.")
    for nome, data, exportado, remessas, *_ in saida:
        print(f"  {data} | {remessas:>7,} remessas | exportado {exportado} | {nome}")
    return saida


def agregar(cur):
    cur.execute("""
      SELECT indicador, data::text, base_codigo::text,
             COUNT(*)::bigint AS remessas_dia,
             COALESCE(SUM(pedidos),0)::bigint AS pedidos_todos,
             COUNT(*) FILTER (WHERE aging_valor > 3)::bigint AS remessas_4,
             COALESCE(SUM(pedidos) FILTER (WHERE aging_valor > 3),0)::bigint AS pedidos_4,
             COUNT(*) FILTER (WHERE aging_valor > 10)::bigint AS remessas_11,
             COALESCE(SUM(pedidos) FILTER (WHERE aging_valor > 10),0)::bigint AS pedidos_11,
             COUNT(*) FILTER (WHERE pedidos=0)::bigint AS remessas_peso_zero
      FROM jt_reconstrucao.painel_detalhe_v1
      WHERE data BETWEEN %s::date AND %s::date
      GROUP BY 1,2,3
    """, (INICIO, FIM))
    recortes = {}
    totais = defaultdict(lambda: [0, 0, 0])
    for ind, dia, cod, linhas, pedidos, r4, p4, r11, p11, zeros in cur.fetchall():
        if (ind, dia, cod) in recortes:
            raise RuntimeError(f"Agregado repetido para {ind}/{dia}/{cod}.")
        dados = tuple(int(x) for x in (linhas, pedidos, r4, p4, r11, p11, zeros))
        recortes[(ind, dia, cod)] = dados
        t = totais[ind]
        t[0] += dados[0]
        t[1] += dados[1]
        t[2] += dados[3]
    for ind, esperado in ESPERADO.items():
        real = tuple(totais[ind])
        print(f"FONTE {ind}: linhas={real[0]:,}, pedidos={real[1]:,}, "
              f"pedidos 4+={real[2]:,}")
        if real != esperado:
            raise RuntimeError(f"FONTE ALTERADA: {ind}: {real} != {esperado}. "
                               "Nao homologar sem revalidar o recorte.")
    return recortes


def volume_orlean(cur, gestao):
    cur.execute("""
      SELECT data::text, base_codigo::text,
             SUM(COALESCE(coletada,0))::bigint,
             SUM(COALESCE(saida_entrega,0))::bigint
      FROM jt_reconstrucao.volume_diario
      WHERE data BETWEEN %s::date AND %s::date
      GROUP BY 1,2
    """, (INICIO, FIM))
    return {(dia, cod): (int(j), int(m)) for dia, cod, j, m in cur.fetchall()
            if cod in gestao}


def gerar_conciliacao(recortes, volumes, gestao):
    campos = ["data", "base_codigo", "base", "sc", "uf", "indicador",
              "vol_coletada_j", "vol_saida_m", "denominador_j_mais_m",
              "remessas_dia", "pedidos_total", "remessas_aging_4_mais",
              "pedidos_aging_4_mais", "remessas_aging_11_mais",
              "pedidos_aging_11_mais", "remessas_pedidos_zero",
              "percentual_aging_4_mais", "status"]
    chaves = set(volumes) | {(dia, cod) for _, dia, cod in recortes}
    por_sc = defaultdict(lambda: [0, 0, 0])
    registros = []
    sem_volume = 0
    divergencias_outlet = []
    impacto_por_indicador = defaultdict(lambda: [0, 0])
    for dia, cod in sorted(chaves):
        g = gestao.get(cod)
        if not g:
            raise RuntimeError(f"Base {cod} presente na view mas ausente da Gestao Orlean.")
        origem = volumes.get((dia, cod))
        j, m = origem if origem else ("", "")
        den = int(j) + int(m) if origem else None
        if origem:
            por_sc[(g["sc"], dia)][0] += den
        for ind in ("sem_mov", "retidos"):
            valores = recortes.get((ind, dia, cod), (0, 0, 0, 0, 0, 0, 0))
            linhas, pedidos, r4, p4, r11, p11, zeros = valores
            pct = round(100 * p4 / den, 4) if den and den > 0 else ""
            status = "PREVIA_DATAS_RETIDOS_PENDENTES" if ind == "retidos" else "PREVIA_A_CONFERIR_JMS"
            if den is None:
                status += "|SEM_VOLUME_OUTLET"
            elif den == 0:
                status += "|VOLUME_ZERO"
            if (den is None or den == 0) and p4:
                sem_volume += 1
                motivo = "SEM_VOLUME_OUTLET" if den is None else "VOLUME_ZERO"
                divergencias_outlet.append([
                    dia, cod, g["base_nome"], g["sc"], g["uf"],
                    ind, motivo, linhas, pedidos, r4, p4,
                ])
                impacto_por_indicador[ind][0] += 1
                impacto_por_indicador[ind][1] += p4
            if dia < INICIO or dia > FIM:
                status += "|DATA_FORA_FAIXA"
            registros.append([dia, cod, g["base_nome"], g["sc"], g["uf"], ind,
                              j, m, den if den is not None else "", linhas,
                              pedidos, r4, p4, r11, p11, zeros, pct, status])
            por_sc[(g["sc"], dia)][1 if ind == "sem_mov" else 2] += p4
    gravar("conciliacao_jms_por_base_dia.csv", campos, registros)
    gravar("pendencias_outlet_base_dia.csv",
           ["data", "base_codigo", "base_nome", "sc", "uf", "indicador",
            "motivo", "remessas_dia", "pedidos_total",
            "remessas_aging_4_mais", "pedidos_aging_4_mais"],
           sorted(divergencias_outlet, key=lambda r: (-r[-1], r[0], r[5], r[1])))
    sc_rows = []
    for (sc, dia), (vol, sm, rt) in sorted(por_sc.items()):
        sc_rows.append([dia, sc, vol, sm, rt,
                        round(100 * sm / vol, 4) if vol else "",
                        round(100 * rt / vol, 4) if vol else "",
                        "PREVIA_NAO_OFICIAL"])
    gravar("conciliacao_jms_por_sc_dia.csv",
           ["data", "sc", "denominador_j_mais_m", "sem_mov_pedidos_4mais",
            "retidos_pedidos_4mais", "pct_sem_mov", "pct_retidos",
            "status"], sc_rows)
    v_total = sum(j + m for j, m in volumes.values())
    sm_total = sum(v[3] for (ind, _, _), v in recortes.items() if ind == "sem_mov")
    rt_total = sum(v[3] for (ind, _, _), v in recortes.items() if ind == "retidos")
    print(f"OUTLET ORLEAN J+M: {v_total:,} volumes.")
    print(f"PERCENTUAIS BRUTOS (NAO HOMOLOGADOS): Sem Mov "
          f"{100*sm_total/v_total:.4f}% | Retidos {100*rt_total/v_total:.4f}%"
          if v_total else "ERRO: sem denominador Outlet.")
    if divergencias_outlet:
        print("PENDENCIAS OUTLET: numerador Aging 4+ sem denominador comparavel")
        for ind in ("sem_mov", "retidos"):
            qt, pedidos = impacto_por_indicador[ind]
            print(f"  {ind}: {qt} base-dia, {pedidos:,} pedidos Aging 4+ "
                  "sem volume correspondente.")
        print(f"  Total: {len(divergencias_outlet)} combinacoes "
              f"em {len({(r[0], r[1]) for r in divergencias_outlet})} "
              "base(s)-dia distintas.")
        print("  Maiores divergencias (data / base / S-C / indicador / pedidos 4+):")
        for dia, cod, nome, sc, uf, ind, motivo, linhas, ped, r4, p4 in sorted(
            divergencias_outlet, key=lambda r: -r[-1]
        )[:20]:
            print(f"    {dia} | {cod} {nome} | {sc} | {ind} | "
                  f"{p4:,} pedidos | {motivo}")
    if not v_total:
        raise RuntimeError("Sem volume Outlet Orlean.")
    if sem_volume:
        raise RuntimeError(f"{sem_volume} base-dia/indicador com pedidos 4+ "
                           "sem Outlet correspondente; veja "
                           "pendencias_outlet_base_dia.csv. NAO HOMOLOGAR.")
    if v_total != 1_334_760:
        raise RuntimeError(f"Denominador {v_total} difere do smoke test 1.334.760. "
                           "Conferir Gestao e Outlet.")


def main():
    print("AUDITORIA DE HOMOLOGACAO — SOMENTE SELECT, SEM DEPLOY.")
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SELECT current_database()")
            if cur.fetchone()[0] != "jt_indicadores":
                raise RuntimeError("Banco inesperado. Abortando.")
            gestao, conflitos = dimensao(cur)
            manifest_retidos(cur)
            recortes = agregar(cur)
            volumes = volume_orlean(cur, gestao)
            gerar_conciliacao(recortes, volumes, gestao)
    print("RELATORIOS DE CONFERENCIA GERADOS. NADA PUBLICADO.")
    print("PROXIMO: preencher data_real_confirmada_no_jms e evidencia_jms "
          "consultando o JMS, e comparar CSV base/dia com o relatorio oficial.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"ERRO: {e}", file=sys.stderr, flush=True)
        sys.exit(1)
