# -*- coding: utf-8 -*-
r"""Auditoria de pre-publicacao Sem Mov/Retidos/Outlet: SOMENTE LEITURA.

Executar:
  .\.venv\Scripts\python.exe .\auditar_publicacao_reconstrucao.py

Nao abre XLSX; nao altera schema, Gestao, remessas, Render ou Outlet.
Gera tres CSV em dados/auditoria_do_zero:
  conciliacao_unidades_sem_mov.csv
  conciliacao_bases_retidos.csv
  correspondencia_datas_retidos.csv

IMPORTANTE: correspondencias do Outlet NAO comprovam qual RM/S/C e dono.
Nenhum codigo novo sera atribuido automaticamente.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
import getpass
import os
from pathlib import Path
import sys

import psycopg

from validar_percentuais_orlean import dimensao, mapear_unidade, normalizar

PASTA = Path(__file__).resolve().parent / "dados" / "auditoria_do_zero"


def conectar():
    host = os.getenv("JT_DB_HOST", "192.168.56.10")
    database = os.getenv("JT_DB_NAME", "jt_indicadores")
    user = os.getenv("JT_DB_USER", "jt_app")
    password = os.getenv("JT_DB_PASSWORD") or getpass.getpass(
        f"Senha PostgreSQL de {user}@{host}/{database}: "
    )
    return psycopg.connect(
        host=host,
        port=int(os.getenv("JT_DB_PORT", "5432")),
        dbname=database, user=user, password=password,
        connect_timeout=12,
        options="-c default_transaction_read_only=on -c statement_timeout=0",
    )


def salvar(nome, colunas, linhas):
    PASTA.mkdir(parents=True, exist_ok=True)
    arquivo = PASTA / nome
    with arquivo.open("w", encoding="utf-8-sig", newline="") as destino:
        csvw = csv.writer(destino, delimiter=";")
        csvw.writerow(colunas)
        csvw.writerows(linhas)
    print(f"CSV: {arquivo}", flush=True)


def catalogo_outlet(linhas):
    por_nome = defaultdict(set)
    por_codigo = defaultdict(set)
    for codigo, nome in linhas:
        codigo = str(codigo or "").strip()
        nome = str(nome or "").strip()
        if codigo and nome:
            por_nome[normalizar(nome)].add(codigo)
            por_codigo[codigo].add(nome)
    return por_nome, por_codigo


def sugerir(unidade, codigo, nome_fonte, por_nome_outlet, por_codigo_outlet,
            por_codigo_gestao, orlean):
    """Sugestao conservadora: so Gestao define RM e S/C."""
    unidade = str(unidade or "").strip()
    codigo = str(codigo or "").strip()
    nome_fonte = str(nome_fonte or "").strip()
    por_nome = set()
    for nome in (unidade, nome_fonte):
        if nome:
            por_nome.update(por_nome_outlet.get(normalizar(nome), set()))

    candidatos = {codigo} if codigo else set()
    candidatos.update(por_nome)
    conhecidos = sorted(x for x in candidatos if x in por_codigo_outlet)
    candidatos_gestao = sorted(x for x in candidatos if x in por_codigo_gestao)
    so_outlet = sorted(x for x in candidatos if x not in por_codigo_gestao)
    if codigo and codigo in por_codigo_gestao:
        situação = "codigo_na_gestao"
    elif len(candidatos_gestao) == 1:
        situação = "candidato_unico_na_gestao_conferir_nome"
    elif len(candidatos_gestao) > 1:
        situação = "multiplos_codigos_na_gestao_nao_incluir"
    elif len(so_outlet) == 1:
        situação = "somente_outlet_confirmar_rm_sc"
    elif len(so_outlet) > 1:
        situação = "multiplos_codigos_outlet_nao_incluir"
    else:
        situação = "sem_correspondencia"
    detalhes = []
    for c in candidatos_gestao:
        d = por_codigo_gestao[c]
        detalhes.append(f"{c}: {d['nome']} | {d['rm']} | {d['sc']}")
    return situação, ",".join(sorted(candidatos)), ",".join(conhecidos), (
        " | ".join(detalhes)
    ), ",".join(x for x in candidatos_gestao if x in orlean)


def verificar_arbitragens(cur):
    cur.execute("SELECT to_regclass('public.jt_arbitragem_ocorrencias')")
    if cur.fetchone()[0] is None:
        print("ARBITRAGENS: tabela public.jt_arbitragem_ocorrencias ausente.")
        return False
    cur.execute("""
        SELECT column_name
          FROM information_schema.columns
         WHERE table_schema='public'
           AND table_name='jt_arbitragem_ocorrencias'
    """)
    colunas = {row[0] for row in cur.fetchall()}
    esperadas = {"remessa", "tipo", "status", "fechada_em"}
    if not esperadas.issubset(colunas):
        print("ARBITRAGENS: colunas faltantes:",
              sorted(esperadas - colunas), flush=True)
        return False
    cur.execute("""
        SELECT tipo, status, COUNT(*)::bigint
          FROM public.jt_arbitragem_ocorrencias
         WHERE tipo IN ('Avaria', 'Extravio', 'PNR')
         GROUP BY tipo, status ORDER BY tipo, status
    """)
    print("\nARBITRAGENS: distribuicao de status (ainda SEM excluir):")
    for tipo, status, quantidade in cur.fetchall():
        print(f"  {tipo} | {status or 'SEM STATUS'} | {quantidade:,}")
    print("FILTRO DE EXCLUSAO: previsto apenas para Processo encerrado / Arbitragem finalizada",
          "com data de fechamento aplicavel ao snapshot.")
    return True


def main():
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            if cur.fetchone()[0] != "jt_indicadores":
                raise RuntimeError("Banco nao e jt_indicadores. Abortando.")
            cur.execute("""
                SELECT base_codigo, base_nome, rm, sc, uf
                  FROM public.jt_gestao_bases
            """)
            por_codigo, por_nome, orlean, conflitos = dimensao(cur.fetchall())
            print(
                f"GESTAO: {len(por_codigo)} codigos | {len(orlean)} Orlean "
                f"| {len(conflitos)} conflitos; F TCM-PA 961621 = "
                f"{por_codigo.get('961621', {}).get('sc', 'AUSENTE')}",
                flush=True,
            )
            cur.execute("""
                SELECT DISTINCT base_codigo, base_nome
                  FROM jt_reconstrucao.volume_diario
            """)
            por_nome_outlet, por_codigo_outlet = catalogo_outlet(cur.fetchall())
            print(
                f"OUTLET: {len(por_codigo_outlet)} codigos de base com nome; "
                "nao atribui RM/S/C.",
                flush=True,
            )

            print("AGREGANDO unidades Sem Mov...", flush=True)
            cur.execute("""
                SELECT unidade_responsavel, base_codigo, COUNT(*)::bigint
                  FROM jt_reconstrucao.sem_mov
                 GROUP BY unidade_responsavel, base_codigo
            """)
            rel_sem = []
            motivos = Counter()
            for unidade, codigo, qtd in cur.fetchall():
                base, motivo = mapear_unidade(
                    unidade, codigo, por_codigo, por_nome, orlean
                )
                if base or motivo == "outra_rm":
                    continue
                situacao, candidatos, no_outlet, detalhes, orlean_possiveis = sugerir(
                    unidade, codigo, "", por_nome_outlet, por_codigo_outlet,
                    por_codigo, orlean,
                )
                motivos[motivo] += qtd
                rel_sem.append((
                    unidade or "", codigo or "", qtd, motivo, situacao,
                    candidatos, no_outlet, detalhes, orlean_possiveis,
                ))
            rel_sem.sort(key=lambda x: (-x[2], str(x[0])))
            salvar(
                "conciliacao_unidades_sem_mov.csv",
                ["unidade_U", "codigo_fonte", "snapshots", "motivo",
                 "classificacao", "candidatos_codigos", "no_outlet",
                 "gestao_atual", "candidatos_orlean_na_gestao"],
                rel_sem,
            )
            print("SEM MOV sem vinculo definitivo:", dict(motivos),
                  f"| {sum(x[2] for x in rel_sem):,} snapshots", flush=True)
            for r in rel_sem[:8]:
                print(f"  {r[0]} | {r[2]:,} | {r[4]} | {r[5]}")

            print("AGREGANDO unidades Retidos...", flush=True)
            cur.execute("""
                SELECT base_codigo, base_nome, COUNT(*)::bigint
                  FROM jt_reconstrucao.retidos
                 GROUP BY base_codigo, base_nome
            """)
            ret_pendente = []
            for codigo, nome, qtd in cur.fetchall():
                codigo = str(codigo or "").strip()
                if codigo in por_codigo:
                    continue
                situacao, candidatos, no_outlet, detalhes, orlean_possiveis = sugerir(
                    "", codigo, nome, por_nome_outlet, por_codigo_outlet,
                    por_codigo, orlean,
                )
                ret_pendente.append((
                    codigo, nome or "", qtd, situacao,
                    candidatos, no_outlet, detalhes, orlean_possiveis,
                ))
            ret_pendente.sort(key=lambda x: (-x[2], str(x[0])))
            salvar(
                "conciliacao_bases_retidos.csv",
                ["codigo_D", "nome_C", "snapshots", "classificacao",
                 "candidatos_codigos", "no_outlet", "gestao_atual",
                 "candidatos_orlean_na_gestao"],
                ret_pendente,
            )
            print(
                f"RETIDOS sem codigo na Gestao: "
                f"{sum(x[2] for x in ret_pendente):,} snapshots "
                f"em {len(ret_pendente)} combinacoes.", flush=True
            )

            cur.execute("""
                SELECT arquivo_origem, MIN(data), MAX(data),
                       COUNT(DISTINCT data), COUNT(*)::bigint,
                       COUNT(*) FILTER (WHERE prevista_entrega IS NULL)::bigint
                  FROM jt_reconstrucao.retidos
                 GROUP BY arquivo_origem
                 ORDER BY MIN(data), arquivo_origem
            """)
            datas = cur.fetchall()
            salvar(
                "correspondencia_datas_retidos.csv",
                ["arquivo_origem", "data_atribuida_min", "data_atribuida_max",
                 "datas_distintas", "snapshots", "sem_previsao_N",
                 "origem_data"],
                [
                    [arquivo, minimo, maximo, dias, qtd, sem_n,
                     "INFERIDA POR ORDEM DE ARQUIVOS; EXIGE CONFIRMACAO JMS"]
                    for arquivo, minimo, maximo, dias, qtd, sem_n in datas
                ],
            )
            print("\nRETIDOS: data de snapshot nao vem da coluna A.")
            print("Datas gravadas por ordem de arquivos, NAO confirmadas pela fonte:")
            for arquivo, minimo, maximo, dias, qtd, sem_n in datas:
                print(f"  {minimo} | {qtd:,} | {arquivo} | {dias} data(s)")
            if len(datas) != 10 or any(r[3] != 1 for r in datas):
                print("ATENCAO: 10 arquivos / 1 data por arquivo NAO conferem!")
            else:
                print("Cobertura estrutural de arquivos/datas OK; "
                      "correspondencia real com o JMS AINDA NAO CONFIRMADA.")

            verificar_arbitragens(cur)
    print("\nCONCLUIDO: apenas SELECT. SEM ALTERAR dados, gestao ou Render.")
    print(
        "Nao atribuir codigos do Outlet diretamente ao RM Orlean. "
        "Nao publicar KPIs antes de confirmar Retidos e exclusoes."
    )


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        sys.exit(1)
