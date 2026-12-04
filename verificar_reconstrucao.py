# -*- coding: utf-8 -*-
r"""Verifica o progresso da reconstrucao J&T SEM IMPORTAR nem ler planilhas.

  python verificar_reconstrucao.py --entrada ".\dados"

Consulta apenas jt_reconstrucao e os NOMES/metadados dos XLSX originais.
Nao chama importador, nao escreve no banco e nao abre os XLSX ou ZIP.
"""
from __future__ import annotations
import argparse
import getpass
import os
from pathlib import Path
import sys

import psycopg


def localizar(entrada: Path, indicador: str):
    pasta = entrada / indicador
    if not pasta.is_dir():
        print(f"  PASTA NAO ENCONTRADA: {pasta}")
        return []
    # nao abre XLSX; so lista NOMES, tamanho e modificacao
    return sorted(
        (p for p in pasta.glob("*.xlsx") if p.is_file() and not p.name.startswith("~$")),
        key=lambda p: p.name.casefold(),
    )


def conectar():
    host = os.getenv("JT_DB_HOST", "192.168.56.10")
    port = int(os.getenv("JT_DB_PORT", "5432"))
    db = os.getenv("JT_DB_NAME", "jt_indicadores")
    user = os.getenv("JT_DB_USER", "jt_app")
    password = os.getenv("JT_DB_PASSWORD") or getpass.getpass(
        f"Senha PostgreSQL de {user}@{host}/{db}: "
    )
    return psycopg.connect(
        host=host, port=port, dbname=db, user=user, password=password,
        connect_timeout=12,
        options="-c default_transaction_read_only=on -c statement_timeout=0",
    )


def existe(cur, nome):
    cur.execute("SELECT to_regclass(%s) IS NOT NULL", (nome,))
    return bool(cur.fetchone()[0])


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--entrada", default="dados")
    args = ap.parse_args()
    entrada = Path(args.entrada).resolve()
    if not entrada.is_dir():
        ap.error(f"Pasta de dados nao encontrada: {entrada}")

    arquivos = {ind: localizar(entrada, ind) for ind in ("sem_mov", "retidos")}
    print("VERIFICACAO: nenhum arquivo XLSX ou ZIP sera aberto.")
    print("BANCO: modo consulta, sem CREATE/INSERT/DELETE/UPDATE.")
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            db = cur.fetchone()[0]
            if db != "jt_indicadores":
                raise RuntimeError(f"Banco inesperado: {db}.")
            ledger = existe(cur, "jt_reconstrucao.cargas")
            print("CONTROLE DE CARGAS:", "EXISTE" if ledger else "NAO EXISTE")
            concluido = True
            for ind in ("sem_mov", "retidos"):
                tabela = f"jt_reconstrucao.{ind}"
                lista = arquivos[ind]
                tabela_existe = existe(cur, tabela)
                print(f"\n=== {ind.upper()} ===")
                print(f"ARQUIVOS XLSX LOCAIS: {len(lista)} (esperados: 10)")
                print(f"TABELA NOVA: {'EXISTE' if tabela_existe else 'NAO EXISTE'}")

                registros = {}
                if ledger:
                    cur.execute(
                        "SELECT arquivo, tamanho_bytes, modificado_ns, "
                        "linhas_lidas, linhas_importadas, sem_aging "
                        "FROM jt_reconstrucao.cargas WHERE indicador=%s",
                        (ind,),
                    )
                    registros = {
                        row[0]: {
                            "tamanho_bytes": int(row[1]),
                            "modificado_ns": int(row[2]),
                            "linhas_lidas": int(row[3]),
                            "linhas_importadas": int(row[4]),
                            "sem_aging": int(row[5]),
                        }
                        for row in cur.fetchall()
                    }
                print(f"ARQUIVOS REGISTRADOS COMO IMPORTADOS: {len(registros)}")
                esperados = {p.name for p in lista}
                faltam = sorted(esperados - set(registros))
                extras = sorted(set(registros) - esperados)
                alterados = []
                linhas_origem = 0
                linhas_novas = 0
                for path in lista:
                    dado = registros.get(path.name)
                    if not dado:
                        print(f"  PENDENTE: {path.name}")
                        continue
                    st = path.stat()
                    if ((st.st_size, st.st_mtime_ns) !=
                            (dado["tamanho_bytes"], dado["modificado_ns"])):
                        alterados.append(path.name)
                        print(f"  ATENCAO: arquivo alterado desde a importacao: {path.name}")
                    else:
                        print(
                            f"  OK: {path.name} | lidas={dado['linhas_lidas']:,}"
                            f" | novas={dado['linhas_importadas']:,}"
                        )
                    linhas_origem += dado["linhas_lidas"]
                    linhas_novas += dado["linhas_importadas"]

                if extras:
                    print(f"  NOTA: {len(extras)} carga(s) de outros arquivos ja registradas.")
                print(f"LINHAS LIDAS DAS FONTES LOCAIS: {linhas_origem:,}")
                print(f"LINHAS INSERIDAS POR ESSAS CARGAS: {linhas_novas:,}")

                colunas_ok = False
                integridade_ok = True
                if tabela_existe:
                    cur.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema='jt_reconstrucao' AND table_name=%s",
                        (ind,),
                    )
                    cols = {row[0] for row in cur.fetchall()}
                    exigidas = {"data", "remessa", "arquivo_origem"}
                    colunas_ok = exigidas.issubset(cols)
                    if not colunas_ok:
                        print("TABELA SEM AS COLUNAS DA RECONSTRUCAO: carga ainda nao iniciada.")
                    else:
                        cur.execute(f"SELECT COUNT(*)::bigint FROM {tabela}")
                        count = int(cur.fetchone()[0])
                        print(f"REGISTROS ATUAIS NA TABELA NOVA: {count:,}")
                        if ledger:
                            cur.execute(
                                "SELECT COALESCE(SUM(linhas_importadas),0)::bigint "
                                "FROM jt_reconstrucao.cargas WHERE indicador=%s",
                                (ind,),
                            )
                            total_registrado = int(cur.fetchone()[0])
                            print(f"REGISTROS TOTAIS REGISTRADOS NO CONTROLE: {total_registrado:,}")
                            if count != total_registrado:
                                print("ALERTA: CONTAGEM DA TABELA DIFERE DO CONTROLE.")
                                integridade_ok = False

                pronto = (
                    len(lista) == 10 and ledger and tabela_existe and colunas_ok
                    and len(faltam) == 0 and len(alterados) == 0
                    and len(esperados) == 10
                    and set(esperados).issubset(registros)
                    and integridade_ok
                )
                print(f"STATUS: {'IMPORTACAO COMPLETA DOS 10 XLSX' if pronto else 'IMPORTACAO INCOMPLETA/NAO CONFIRMADA'}")
                concluido &= bool(pronto)

            print("\n=== RESUMO ===")
            if concluido:
                print("20/20 arquivos locais registrados e dados nas tabelas novas.")
                print("Isto NAO significa que o dashboard de producao foi migrado.")
            else:
                print("Ainda NAO ha comprovacao de 20/20 arquivos importados.")
                print("NAO apague o historico nem rode recarga destrutiva.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Exception, KeyboardInterrupt) as exc:
        print(f"ERRO AO VERIFICAR: {exc}", file=sys.stderr)
        sys.exit(1)
