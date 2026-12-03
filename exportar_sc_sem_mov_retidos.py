# -*- coding: utf-8 -*-
r"""Exporta SOMENTE numeros de remessas UNICAS de um S/C na semana.

Cada numero de remessa aparece UMA vez por indicador (Sem Mov e Retidos),
mesmo se tiver varios registros/snapshots entre as datas.
Mesmas regras do dashboard: gestao atual, aging >=4, arbitragem encerrada
excluida, e somente remessas com pedidos > 0.

Exemplo (PowerShell):
  .\.venv\Scripts\python.exe .\exportar_sc_sem_mov_retidos.py --nome Jadson --inicio 2026-11-23 --fim 2026-11-29

Leitura apenas; nao altera banco, checkpoints nem importacao.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date
from pathlib import Path
import getpass
import os
import re
import sys

import psycopg
from psycopg.rows import dict_row
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parent
EXPORTS = ROOT / "dados" / "exportacoes_auditoria"

# Exatamente o mesmo filtro temporal de arquivos.py do dashboard.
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
          NULLIF(LEFT(BTRIM(a.fechada_em::text), 10), '')::date
              <= d.data::date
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
        host=host, port=port, dbname=db, user=user, password=senha,
        connect_timeout=15, options="-c statement_timeout=0",
        row_factory=dict_row,
    )


def texto(v):
    return str(v or "").strip()


def formatar(ws, widths, header=True):
    ws.freeze_panes = "A2"
    ws.sheet_view.showGridLines = False
    if header:
        for cell in ws[1]:
            cell.fill = PatternFill("solid", fgColor="203E55")
            cell.font = Font(color="FFFFFF", bold=True)
            cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.row_dimensions[1].height = 32
    for ix, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(ix)].width = width
    ws.auto_filter.ref = ws.dimensions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nome", default="Jadson")
    parser.add_argument("--inicio", default="2026-11-23")
    parser.add_argument("--fim", default="2026-11-29")
    args = parser.parse_args()
    nome = args.nome.strip()
    if not nome or any(ch in nome for ch in ("/", "\\", "%", "_")):
        parser.error("Nome invalido.")
    inicio, fim = date.fromisoformat(args.inicio), date.fromisoformat(args.fim)
    if inicio > fim or (fim - inicio).days > 60:
        parser.error("Periodo invalido (maximo 61 dias).")

    arquivo = EXPORTS / (
        f"{re.sub(r'[^a-zA-Z0-9]+', '_', nome).strip('_')}"
        f"_REMESSAS_UNICAS_4mais_{inicio}_a_{fim}.xlsx"
    )
    if arquivo.exists():
        raise FileExistsError(
            f"Ja existe: {arquivo}. Renomeie ou mova o arquivo antes de reexportar."
        )

    with conectar() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        with conn.cursor() as cur:
            cur.execute("SELECT current_database() AS banco")
            if cur.fetchone()["banco"] != "jt_indicadores":
                raise RuntimeError("Conexao com banco diferente de jt_indicadores.")

            cur.execute("""
                SELECT base_codigo::text AS base_codigo, base_nome, sc, rm, uf
                FROM public.jt_gestao_bases
            """)
            gestao = {}
            for r in cur.fetchall():
                codigo = texto(r["base_codigo"])
                if codigo in gestao and gestao[codigo] != r:
                    raise RuntimeError(f"Codigo duplicado na Gestao: {codigo}")
                gestao[codigo] = r

            codigos = sorted(
                codigo for codigo, g in gestao.items()
                if "orlean" in texto(g["rm"]).casefold()
                and nome.casefold() in texto(g["sc"]).casefold()
            )
            if not codigos:
                raise RuntimeError(
                    f"Nenhuma base atribuida a {nome!r} na Gestao atual do Orlean."
                )

            print(f"S/C: {nome} | {len(codigos)} bases")
            print(f"PERIODO: {inicio} a {fim} | AGING: 4 DIAS OU MAIS")
            print("Buscando SOMENTE remessas distintas por semana...")

            # Esta contagem replica COUNT(DISTINCT remessa) do dashboard:
            # positivo, BTRIM, aging >= 4, Gestao atual e arbitragem.
            sql_contagem = f"""
                SELECT d.indicador,
                       COUNT(DISTINCT NULLIF(BTRIM(d.remessa), ''))
                           FILTER (WHERE COALESCE(d.pedidos, 0) > 0)::bigint
                           AS unicos
                FROM public.sem_mov_retidos_detalhe AS d
                WHERE d.data >= %s::date AND d.data <= %s::date
                  AND d.base_codigo::text = ANY(%s::text[])
                  AND d.indicador IN ('sem_mov', 'retidos')
                  AND d.aging_valor >= 4
                  {FILTRO_ARBITRAGENS}
                GROUP BY d.indicador
            """
            cur.execute(sql_contagem, (inicio, fim, codigos))
            contagem_banco = {
                r["indicador"]: int(r["unicos"]) for r in cur.fetchall()
            }

            # Apenas registros com remessa real e pedidos >0 entram no
            # conjunto de unicos. Cada remessa e agrupada em Python por
            # indicador e ID, atraves de todos os dias da semana.
            sql = f"""
                SELECT d.data::date::text AS dia,
                       d.indicador, BTRIM(d.remessa) AS remessa,
                       d.base_codigo::text AS base_codigo, d.base_nome,
                       d.pedidos, d.aging_valor, d.aging_label, d.motivo,
                       d.arquivo, d.sc, d.rm
                FROM public.sem_mov_retidos_detalhe AS d
                WHERE d.data >= %s::date AND d.data <= %s::date
                  AND d.base_codigo::text = ANY(%s::text[])
                  AND d.indicador IN ('sem_mov', 'retidos')
                  AND d.aging_valor >= 4
                  AND COALESCE(d.pedidos, 0) > 0
                  AND NULLIF(BTRIM(d.remessa), '') IS NOT NULL
                  {FILTRO_ARBITRAGENS}
                ORDER BY d.indicador, d.remessa, d.data DESC,
                         d.aging_valor DESC, d.base_codigo
            """
            cur.execute(sql, (inicio, fim, codigos))
            registros = cur.fetchall()

    agrupados = {}
    for r in registros:
        tipo = r["indicador"]
        remessa = texto(r["remessa"])
        chave = (tipo, remessa)
        dia = r["dia"]
        if chave not in agrupados:
            agrupados[chave] = {
                "atual": r, "primeiro": dia, "ultimo": dia,
                "ocorrencias": 0, "dias": set(), "bases": set(),
                "aging_maximo": int(r["aging_valor"]),
            }
        x = agrupados[chave]
        x["primeiro"] = min(x["primeiro"], dia)
        x["ultimo"] = max(x["ultimo"], dia)
        x["ocorrencias"] += 1
        x["dias"].add(dia)
        x["bases"].add(texto(r["base_codigo"]))
        x["aging_maximo"] = max(x["aging_maximo"], int(r["aging_valor"]))
        # ORDER BY data desc garante que o primeiro registro e o mais recente.

    por_tipo = {
        tipo: sorted(
            (x for (k_tipo, _), x in agrupados.items() if k_tipo == tipo),
            key=lambda x: texto(x["atual"]["remessa"]),
        )
        for tipo in ("sem_mov", "retidos")
    }
    for tipo in ("sem_mov", "retidos"):
        esperado = contagem_banco.get(tipo, 0)
        obtido = len(por_tipo[tipo])
        if obtido != esperado:
            raise RuntimeError(
                f"DIVERGENCIA {tipo}: banco informou {esperado} remessas unicas, "
                f"mas a lista tem {obtido}. Nenhum Excel sera salvo."
            )

    wb = Workbook()
    confer = wb.active
    confer.title = "Conferencia"
    confer.append([
        "Indicador", "Periodo", "Aging", "Remessas unicas (banco)",
        "Remessas na lista", "Resultado",
    ])
    for tipo in ("sem_mov", "retidos"):
        qtde = len(por_tipo[tipo])
        confer.append([
            tipo, f"{inicio} a {fim}", "4 dias ou mais",
            contagem_banco.get(tipo, 0), qtde, "CONFERE",
        ])
        print(
            f"{tipo.upper()}: {qtde:,} REMESSAS UNICAS no periodo "
            f"(banco e lista conferidos)"
        )
    formatar(confer, [18, 29, 21, 28, 24, 18])

    headers = [
        "Numero da remessa", "Base (ultima aparicao)", "Nome da base",
        "S/C atual", "Primeiro dia 4+", "Ultimo dia 4+",
        "Aging ultimo registro", "Aging maximo na semana",
        "Dias em que apareceu", "Registros na semana",
        "Base(s) durante a semana", "Motivo ultimo registro",
        "Arquivo do ultimo registro",
    ]
    for tipo, aba in (("sem_mov", "Sem_Mov_UNICOS"),
                      ("retidos", "Retidos_UNICOS")):
        ws = wb.create_sheet(aba)
        ws.append(headers)
        for x in por_tipo[tipo]:
            r = x["atual"]
            codigo = texto(r["base_codigo"])
            g = gestao.get(codigo, {})
            ws.append([
                texto(r["remessa"]), codigo,
                texto(g.get("base_nome")) or texto(r["base_nome"]),
                texto(g.get("sc")),
                x["primeiro"], x["ultimo"], int(r["aging_valor"]),
                x["aging_maximo"], len(x["dias"]), x["ocorrencias"],
                ", ".join(sorted(x["bases"])), texto(r["motivo"]),
                texto(r["arquivo"]),
            ])
        formatar(ws, [24, 24, 27, 30, 20, 20, 24, 24, 24, 22, 30, 42, 58])
        ws.column_dimensions["A"].number_format = "@"  # ID texto, sem notacao cientifica

    guia = wb.create_sheet("Criterios")
    for row in [
        ["Fonte", "PostgreSQL VM (somente leitura)"],
        ["S/C", nome],
        ["Periodo", f"{inicio} a {fim}, inclusive"],
        ["Aging", "4 dias ou mais (>=4, inclui 4,5,6...)"],
        ["Unicidade", "Cada numero de remessa uma vez POR INDICADOR na semana"],
        ["Filtro", "Bases atualmente vinculadas ao S/C na Gestao Orlean"],
        ["Exclusao", "Arbitragens finais de Avaria/Extravio/PNR conforme dashboard"],
        ["Pedidos", "Somente remessas com pedidos >0 e numero nao vazio"],
        ["Data da remessa", "Ultima data elegivel apresentada; primeira data tambem incluida"],
        ["Observacao", "O mesmo ID pode constar em Sem Mov e Retidos (indicadores distintos)"],
        ["Status", "Lista e COUNT(DISTINCT remessa) comparados no banco"],
    ]:
        guia.append(row)
    formatar(guia, [26, 90], header=False)

    EXPORTS.mkdir(parents=True, exist_ok=True)
    temporario = arquivo.with_name(arquivo.stem + ".tmp.xlsx")
    try:
        wb.save(temporario)
        temporario.replace(arquivo)
    finally:
        if temporario.exists():
            temporario.unlink()
    print("ARQUIVO:", arquivo)
    print("DADOS: 1 LINHA POR REMESSA UNICA, SEM REPETICOES ENTRE DIAS.")
    print("Nenhuma alteracao feita no PostgreSQL.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        sys.exit(1)
