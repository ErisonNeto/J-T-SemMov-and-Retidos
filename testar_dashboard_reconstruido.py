# -*- coding: utf-8 -*-
r"""Smoke test real do painel reconstruido, sem publicar / sem alterar banco.

Executar do clone da branch na VM:
  .\.venv\Scripts\python.exe .\testar_dashboard_reconstruido.py
Ou copiar app.py, arquivos.py, config.py, exclusoes.py e este script
para a pasta operacional, mas NAO reiniciar Render.

A rotina usa JT API com chave digitada sem eco, apenas SELECT.
Datas de Retidos continuam sem homologacao externa: teste tecnico, nao KPI oficial.
"""
from __future__ import annotations

import getpass
import os
import sys

# Isola o modo experimental neste processo, antes dos imports do dashboard.
os.environ["JT_DATA_SOURCE"] = "reconstrucao"
if not os.getenv("JT_API_KEY", "").strip():
    key = getpass.getpass("Chave JT API (entrada oculta): ").strip()
    if not key:
        sys.exit("ERRO: chave JT API obrigatoria. Nada alterado.")
    os.environ["JT_API_KEY"] = key

import arquivos
import app

INI, FIM = "2026-11-23", "2026-12-02"
EXPECTED = {
    "sem_mov": {"linhas": 716_905, "pedidos": 902_982},
    "retidos": {"linhas": 60_742, "pedidos": 69_556},
}


def check(cond, msg):
    if not cond:
        raise RuntimeError("FALHOU: " + msg)


def run():
    check(arquivos._DATA_SOURCE == "reconstrucao", "modo errado")
    print("TESTE LOCAL: JT_DATA_SOURCE=reconstrucao, sem deploy.")
    print("FONTE:", arquivos._DETALHE_TABLE)
    raw = arquivos.carregar()
    check(not raw.empty, "resumo vazio")

    for ind, esperado in EXPECTED.items():
        subset = raw.loc[raw["indicador"] == ind]
        check(
            sorted(subset["data"].unique()) == [
                "2026-11-23", "2026-11-24", "2026-11-25",
                "2026-11-26", "2026-11-27", "2026-11-28",
                "2026-11-29", "2026-11-30", "2026-12-01",
                "2026-12-02",
            ],
            f"{ind}: cobertura de datas divergente",
        )
        linhas = int(subset["linhas"].sum())
        pedidos = int(subset["pedidos"].sum())
        check((linhas, pedidos) == (esperado["linhas"], esperado["pedidos"]),
              f"{ind}: resumo difere da view materializada "
              f"(linhas={linhas}, pedidos={pedidos})")
        print(f"RESUMO {ind}: {linhas:,} remessas-dia; {pedidos:,} pedidos OK")

        f = app.filters(indicador=ind)
        check(f["datas"][0] == INI and f["datas"][-1] == FIM,
              f"{ind}: filtro de datas")
        check(f["rm"] == "Orlean" and f["bases"],
              f"{ind}: nenhum filtro de base")

        dash = app.dashboard(
            indicador=ind, data_inicial=INI, data_final=FIM,
            uf="", sc="", base="",
        )
        real4 = int(subset.loc[subset["aging_valor"] > 3, "pedidos"].sum())
        check(dash["metrics"]["acima_3"]["atual"] == real4,
              f"{ind}: numerador do dashboard difere do SQL")
        check(dash["fonte"]["modo_fonte"] == "reconstrucao",
              f"{ind}: UI sem identificar origem")

        consulta = app.consulta_aging(
            indicador=ind, data_inicial=INI, data_final=FIM,
            uf="", sc="", base="", aging="4mais",
        )
        check(consulta["total_pedidos"] == real4,
              f"{ind}: ferramenta Aging nao bate com dashboard")
        print(f"DASHBOARD {ind}: aging 4+ {real4:,} pedidos OK")

        unico = app.pacotes_unicos(
            indicador=ind, data_inicial="2026-11-27",
            data_final="2026-11-27", uf="", sc="", base="",
            aging="4mais",
        )
        check(unico["pacotes_unicos"] is not None,
              f"{ind}: remessas unicas nao homologadas: {unico['aviso']}")
        check(not unico["aviso"], f"{ind}: detalhe avisou divergencia")
        print(f"REMESSAS UNICAS {ind} (27/11): "
              f"{unico['pacotes_unicos']:,} remessas; "
              f"{unico['acumulado']:,} pedidos OK")

        comparacao = app.comparacao_pacotes_unicos(
            indicador=ind,
            data_inicial="2026-11-30", data_final="2026-12-02",
            uf="", sc="", base="",
        )
        check(not comparacao["aviso"],
              f"{ind}: comparacao semanal divergente: {comparacao['aviso']}")
        if all(comparacao["periodos"].get(k) for k in
               ("anterior_completo", "atual_completo")):
            for chave in ("acima_3", "acima_10"):
                esperado = app.variacao(
                    comparacao["atual"][chave],
                    comparacao["anterior"][chave],
                )
                check(comparacao["variacao"][chave] == esperado,
                      f"{ind}: variacao de UNICOS difere dos remessas distintas")
            print(f"VARIACAO DE UNICOS {ind}: valores conferidos separadamente "
                  "do acumulado.")
        print(f"COMPARACAO SEMANAL {ind}: OK")

        foto = app.snapshot(indicador=ind, data="2026-11-27",
                           uf="", sc="", base="")
        esperado_dia = int(subset.loc[subset["data"] == "2026-11-27",
                                     "linhas"].sum())
        check(foto["total"]["total"] == esperado_dia,
              f"{ind}: snapshot nao contabiliza remessas corretamente")
        print(f"SNAPSHOT {ind} (27/11): {esperado_dia:,} remessas OK")

    # Percentuais de ambas as fontes usam o MESMO denominador Outlet J+M.
    dash = app.dashboard(indicador="sem_mov", data_inicial=INI,
                         data_final=FIM, uf="", sc="", base="")
    p = dash["volumetria"]
    check(p["total"] is not None and p["total"] > 0,
          "Outlet nao retornou denominador")
    alertas_cobertura = 0
    for ind in ("sem_mov", "retidos"):
        check(p[ind]["pedidos"] is not None,
              f"{ind}: numerador nao retornado: {p['aviso']}")
        if p[ind]["percentual"] is None:
            # Dados com base-dia sem Outlet NAO podem gerar taxa. Isso nao e
            # erro da API: e BLOQUEIO CORRETO da homologacao.
            check(p[ind].get("pendencias_outlet", 0) > 0,
                  f"{ind}: taxa nula sem diagnostico de base-dia: {p['aviso']}")
            alertas_cobertura += 1
            print(f"PERCENTUAL {ind}: INDISPONIVEL - "
                  f"{p[ind]['pendencias_outlet']} base(s)-dia sem Outlet; "
                  f"{p[ind]['pedidos_sem_volume']:,} pedidos 4+ afetados. "
                  "NAO HOMOLOGAR.")
            continue
        expected = round(100 * p[ind]["pedidos"] / p["total"], 2)
        check(p[ind]["percentual"] == expected,
              f"{ind}: percentual nao bate numerador/denominador")
        print(f"PERCENTUAL {ind}: {p[ind]['percentual']:.2f}% "
              f"de {p['total']:,} volumes J+M (operacional, NAO homologado)")
    check(arquivos._DATA_SOURCE == "reconstrucao", "fonte mudou durante teste")
    print("SMOKE TEST DE INTEGRACAO PASSOU: funcoes usam fonte reconstruida.")
    if alertas_cobertura:
        print(f"ATENCAO: {alertas_cobertura} taxa(s) bloqueada(s) corretamente "
              "por ausencia de volume Outlet comparavel por base/dia.")
    print("AVISO: as datas Retidos continuam inferidas; SEM PUBLICAR KPI.")
    print("Nenhuma tabela alterada. Render permanece em modo legado.")


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        sys.exit(1)
