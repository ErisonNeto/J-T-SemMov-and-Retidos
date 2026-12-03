# -*- coding: utf-8 -*-
r"""Exporta remessas de Sem Mov e Retidos de um S/C com aging >=4 dias.

Somente leitura no PostgreSQL da VM. Nao atualiza registros, checkpoints,
nem depende das planilhas JMS locais. Resultado em XLSX no PC J&T.

Exemplo:
 .\.venv\Scripts\python.exe .\exportar_sc_sem_mov_retidos.py --nome Jadson --inicio 2026-11-23 --fim 2026-11-29
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, timedelta
import getpass
import os
from pathlib import Path
import re
import sys

import psycopg
from psycopg.rows import dict_row
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parent
EXPORTS = ROOT / "dados" / "exportacoes_auditoria"
HEADERS = [
    "Data", "Indicador", "Remessa", "Pedidos", "Codigo base", "Nome base",
    "S/C no registro", "S/C gestao atual", "R/M no registro",
    "R/M gestao atual", "UF", "Regional", "Aging original", "Aging dias",
    "Aging 4+ dias", "Faixa aging", "Motivo", "Arquivo origem",
    "Criterio de vinculo com S/C",
]
MAX_DATA_ROWS = 1048575

# Espelha o filtro aplicado pelo dashboard em arquivos.py, inclusive a
# regra temporal: nao exclui snapshots anteriores ao fechamento.
FILTRO_ARBITRAGENS = """
AND NOT EXISTS (
    SELECT 1
    FROM public.jt_arbitragem_ocorrencias AS a
    WHERE a.remessa = d.remessa
      AND NULLIF(BTRIM(a.remessa), '') IS NOT NULL
      AND a.tipo IN ('Avaria', 'Extravio', 'PNR')
      AND UPPER(BTRIM(COALESCE(a.status, ''))) IN (
          'PROCESSO ENCERRADO', 'ARBITRAGEM FINALIZADA'
      )
      AND (
          NULLIF(LEFT(BTRIM(a.fechada_em::text), 10), '')::date <= d.data::date
          OR NULLIF(BTRIM(a.fechada_em::text), '') IS NULL
      )
)
"""


def conectar():
    host = os.getenv("JT_DB_HOST", "192.168.56.10")
    port = int(os.getenv("JT_DB_PORT", "5432"))
    db = os.getenv("JT_DB_NAME", "jt_indicadores")
    user = os.getenv("JT_DB_USER", "jt_app")
    senha = os.getenv("JT_DB_PASSWORD") or getpass.getpass(
        f"Senha PostgreSQL de {user}@{host}/{db}: "
    )
    return psycopg.connect(
        host=host, port=port, dbname=db, user=user,
        password=senha, connect_timeout=15,
        row_factory=dict_row, options="-c statement_timeout=0"
    )


def normal(v):
    return str(v or "").strip()


def faixa(aging):
    if aging is None:
        return "Sem aging"
    n = int(aging)
    return "4 dias" if n == 4 else "5 a 10 dias" if 5 <= n <= 10 else "Acima de 10 dias" if n > 10 else "Menos de 4 dias"


def novo_agregado():
    return {
        "linhas": 0, "pedidos": 0, "pedidos_mais3": 0,
        "remessas": set(), "remessas_mais3": set(),
        "pedidos_acima10": 0, "remessas_acima10": set()
    }


def atualizar(agg, remessa, pedidos, aging):
    agg["linhas"] += 1
    agg["pedidos"] += pedidos
    # Mesma regra de COUNT(DISTINCT remessa) no dashboard:
    # somente remessas com pedidos > 0 entram na contagem de unicos.
    if pedidos > 0 and remessa:
        agg["remessas"].add(remessa)
    if aging is not None and int(aging) >= 4:
        agg["pedidos_mais3"] += pedidos
        if pedidos > 0 and remessa:
            agg["remessas_mais3"].add(remessa)
    if aging is not None and int(aging) > 10:
        agg["pedidos_acima10"] += pedidos
        if pedidos > 0 and remessa:
            agg["remessas_acima10"].add(remessa)


def resumo(agg):
    return (
        agg["linhas"], len(agg["remessas"]), agg["pedidos"],
        len(agg["remessas_mais3"]), agg["pedidos_mais3"]
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nome", default="Jadson")
    parser.add_argument("--inicio", default="2026-11-23")
    parser.add_argument("--fim", default="2026-11-29")
    args = parser.parse_args()

    inicio, fim = date.fromisoformat(args.inicio), date.fromisoformat(args.fim)
    if inicio > fim or (fim - inicio).days > 60:
        parser.error("Informe periodo valido de ate 61 dias.")
    nome = args.nome.strip()
    if not nome or any(x in nome for x in ("/", "\\", "%", "_")):
        parser.error("Informe nome sem barra nem caracteres coringa SQL.")
    like = "%" + nome + "%"
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", nome).strip("_")
    saida = EXPORTS / (
        f"{slug}_SemMov_Retidos_4dias_ou_mais_{inicio.isoformat()}_a_{fim.isoformat()}.xlsx"
    )
    if saida.exists():
        raise RuntimeError(
            f"Arquivo ja existe: {saida}. Renomeie o arquivo antigo antes "
            "de refazer a exportacao; nenhum dado sera sobrescrito."
        )

    wb = Workbook(write_only=True)
    detalhes = {}
    folha_num = {"sem_mov": 1, "retidos": 1}
    folha_linhas = {"sem_mov": 0, "retidos": 0}

    def aba(tipo):
        titulo = ("Sem_Mov" if tipo == "sem_mov" else "Retidos")
        num = folha_num[tipo]
        ws = wb.create_sheet(titulo if num == 1 else f"{titulo}_{num}")
        ws.append(HEADERS)
        detalhes[tipo] = ws
        folha_linhas[tipo] = 0
        return ws

    for tipo in ("sem_mov", "retidos"):
        aba(tipo)

    diarios = defaultdict(novo_agregado)
    bases_dia = defaultdict(novo_agregado)
    semana = defaultdict(novo_agregado)
    bases_semana = defaultdict(novo_agregado)
    encontrados = 0

    with conectar() as conn:
        # Garante que esta exportacao nao execute comandos de escrita.
        conn.execute("SET TRANSACTION READ ONLY")
        with conn.cursor() as cur:
            cur.execute("SELECT current_database() AS banco")
            banco = cur.fetchone()["banco"]
            if banco != "jt_indicadores":
                raise RuntimeError(f"Banco inesperado: {banco}")

            cur.execute("""
                SELECT base_codigo::text AS base_codigo, base_nome, sc, rm, uf
                FROM public.jt_gestao_bases
            """)
            gestao = {}
            for g in cur.fetchall():
                cod = normal(g["base_codigo"])
                if cod in gestao and gestao[cod] != g:
                    raise RuntimeError(
                        f"Gestao publicada tem duplicidade conflitante: base {cod}"
                    )
                gestao[cod] = g
            orlean = {
                cod for cod, g in gestao.items()
                if "orlean" in normal(g["rm"]).casefold()
            }
            bases_jadson = {
                cod for cod in orlean
                if nome.casefold() in normal(gestao[cod]["sc"]).casefold()
            }

            print(f"BANCO: {banco} | S/C buscado: {nome}")
            print(f"PERIODO: {inicio} a {fim} | FILTRO: aging >= 4 dias (4+)")
            print(f"BASES NA GESTAO ATUAL DO S/C: {len(bases_jadson)}")
            for cod in sorted(bases_jadson):
                g = gestao[cod]
                print(f"  {cod} | {normal(g['base_nome'])} | {normal(g['sc'])}")

            cur.execute(f"""
                SELECT d.data::date::text AS dia, d.indicador,
                       COUNT(*)::bigint AS linhas
                FROM public.sem_mov_retidos_detalhe AS d
                WHERE d.data >= %s::date AND d.data <= %s::date
                  AND d.indicador IN ('sem_mov', 'retidos')
                  AND d.base_codigo::text = ANY(%s::text[])
                  {FILTRO_ARBITRAGENS}
                GROUP BY d.data::date, d.indicador
            """, (inicio, fim, list(orlean)))
            cobertura = {
                (r["dia"], r["indicador"]): int(r["linhas"])
                for r in cur.fetchall()
            }

        # Cursor de servidor: sem carregar todas as remessas em memoria.
        with conn.cursor(name="exportacao_sc_remessas") as cur:
            cur.itersize = 4000
            cur.execute(f"""
                SELECT d.data::date::text AS dia, d.indicador, d.remessa,
                       d.pedidos, d.base_codigo::text AS base_codigo,
                       d.base_nome, d.sc, d.rm, d.uf, d.regional,
                       d.aging_label, d.aging_valor, d.motivo, d.arquivo,
                       d.acima_3
                FROM public.sem_mov_retidos_detalhe AS d
                WHERE d.data >= %s::date AND d.data <= %s::date
                  AND d.indicador IN ('sem_mov', 'retidos')
                  AND d.aging_valor >= 4
                  AND d.base_codigo::text = ANY(%s::text[])
                  {FILTRO_ARBITRAGENS}
                ORDER BY d.indicador, d.data, d.base_codigo, d.remessa
            """, (inicio, fim, list(bases_jadson)))
            for r in cur:
                tipo = r["indicador"]
                cod = normal(r["base_codigo"])
                g = gestao.get(cod, {})
                remessa = normal(r["remessa"])
                pedidos = int(r["pedidos"] or 0)
                aging = r["aging_valor"]
                atual = cod in bases_jadson
                antigo = nome.casefold() in normal(r["sc"]).casefold()
                criterio = (
                    "Gestao atual e registro" if antigo
                    else "Gestao atual (snapshot com S/C diferente)"
                )
                if folha_linhas[tipo] >= MAX_DATA_ROWS:
                    folha_num[tipo] += 1
                    aba(tipo)
                detalhes[tipo].append([
                    r["dia"], tipo, remessa, pedidos, cod,
                    normal(r["base_nome"]) or normal(g.get("base_nome")),
                    normal(r["sc"]), normal(g.get("sc")),
                    normal(r["rm"]), normal(g.get("rm")),
                    normal(r["uf"]) or normal(g.get("uf")),
                    normal(r["regional"]),
                    normal(r["aging_label"]), aging,
                    int(aging is not None and int(aging) >= 4),
                    faixa(aging), normal(r["motivo"]), normal(r["arquivo"]),
                    criterio,
                ])
                folha_linhas[tipo] += 1
                atualizar(diarios[(r["dia"], tipo)], remessa, pedidos, aging)
                atualizar(bases_dia[(r["dia"], tipo, cod)], remessa, pedidos, aging)
                atualizar(semana[tipo], remessa, pedidos, aging)
                atualizar(bases_semana[(tipo, cod)], remessa, pedidos, aging)
                encontrados += 1

    if encontrados == 0:
        print("NENHUMA REMESSA encontrada para este nome/periodo.")
        print("Confirme se Jadson aparece como S/C na gestao ou nos snapshots.")
        return

    ws = wb.create_sheet("Resumo_por_dia")
    ws.append([
        "Data", "Indicador", "Linhas", "Remessas unicas no dia",
        "Pedidos acumulados", "Remessas aging 4+", "Pedidos aging 4+",
        "Cobertura do indicador no banco",
    ])
    d = inicio
    while d <= fim:
        for tipo in ("sem_mov", "retidos"):
            v = diarios[(d.isoformat(), tipo)]
            cobertura_ok = cobertura.get((d.isoformat(), tipo), 0) > 0
            ws.append([
                d.isoformat(), tipo, *resumo(v),
                "Com snapshot regional" if cobertura_ok else "SEM SNAPSHOT REGIONAL",
            ])
        d += timedelta(days=1)

    ws = wb.create_sheet("Resumo_por_base_dia")
    ws.append([
        "Data", "Indicador", "Codigo base", "Nome base", "S/C atual",
        "Linhas", "Remessas unicas", "Pedidos",
        "Remessas aging 4+", "Pedidos aging 4+",
    ])
    for (dia, tipo, cod), agg in sorted(bases_dia.items()):
        g = gestao.get(cod, {})
        ws.append([
            dia, tipo, cod, normal(g.get("base_nome")), normal(g.get("sc")),
            *resumo(agg),
        ])

    ws = wb.create_sheet("Resumo_semanal")
    ws.append([
        "Indicador", "Inicio", "Fim", "Linhas",
        "Pacotes unicos na semana", "Pedidos acumulados na semana",
        "Pacotes unicos acima de 10 dias", "Pedidos acima de 10 dias",
        "Comparacao dashboard",
    ])
    for tipo in ("sem_mov", "retidos"):
        agg = semana[tipo]
        ws.append([
            tipo, inicio.isoformat(), fim.isoformat(), agg["linhas"],
            len(agg["remessas"]), agg["pedidos"],
            len(agg["remessas_acima10"]), agg["pedidos_acima10"],
            "4 dias ou mais; mesmas bases da Gestao atual e exclusoes de arbitragens",
        ])
        print(
            f"RESUMO SEMANAL {tipo}: {agg['pedidos']:,} pedidos acumulados; "
            f"{len(agg['remessas']):,} pacotes unicos; "
            f"acima de 10 dias: {agg['pedidos_acima10']:,} pedidos"
        )

    ws = wb.create_sheet("Resumo_por_base_semana")
    ws.append([
        "Indicador", "Codigo base", "Nome base", "S/C gestao atual",
        "Linhas", "Pacotes unicos na semana", "Pedidos acumulados na semana",
        "Pacotes unicos acima de 10 dias", "Pedidos acima de 10 dias",
    ])
    for (tipo, cod), agg in sorted(bases_semana.items()):
        g = gestao.get(cod, {})
        ws.append([
            tipo, cod, normal(g.get("base_nome")), normal(g.get("sc")),
            agg["linhas"], len(agg["remessas"]), agg["pedidos"],
            len(agg["remessas_acima10"]), agg["pedidos_acima10"],
        ])

    ws = wb.create_sheet("Bases_gestao_atual")
    ws.append(["Codigo base", "Nome base", "S/C atual", "R/M atual", "UF"])
    for cod in sorted(bases_jadson):
        g = gestao[cod]
        ws.append([
            cod, normal(g["base_nome"]), normal(g["sc"]),
            normal(g["rm"]), normal(g["uf"]),
        ])

    ws = wb.create_sheet("Instrucoes")
    for row in [
        ["Fonte", "PostgreSQL local; public.sem_mov_retidos_detalhe"],
        ["Periodo", f"{inicio} a {fim} (inclusive)"],
        ["Responsavel", nome],
        ["Filtro", "Somente aging maior ou igual a 4 dias (4, 5, 6, ...)"],
        ["Criterio", "Bases vinculadas ao S/C na Gestao atual (igual ao dashboard)"],
        ["Regional", "Bases Orlean na Gestao atual; exclui arbitragens finalizadas conforme dashboard"],
        ["Linhas", "Registros da fonte por dia; nao sao remessas unicas da semana"],
        ["Pedidos", "Soma da coluna pedidos; pode repetir entre snapshots diarios"],
        ["Remessas unicas", "Distinct remessa com pedidos >0; resumo semanal distinto em todo o periodo"],
        ["Aging 4+", "Inclui exatamente 4 dias, 5, 6, 7 etc; nao equivale a SLA vencido"],
        ["Cobertura", "Ausencia de snapshot regional nao significa zero operacional"],
        ["Alteracao no banco", "Nenhuma; transacao read-only"],
        ["Remessas totais exportadas", encontrados],
    ]:
        ws.append(row)

    EXPORTS.mkdir(parents=True, exist_ok=True)
    temporario = saida.with_name(saida.stem + ".tmp.xlsx")
    try:
        wb.save(temporario)
        temporario.replace(saida)
    finally:
        if temporario.exists():
            temporario.unlink()
    print(f"EXPORTACAO CONCLUIDA: {encontrados:,} registros")
    print("ARQUIVO:", saida)
    print("NENHUM DADO ALTERADO NO POSTGRESQL.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        sys.exit(1)
