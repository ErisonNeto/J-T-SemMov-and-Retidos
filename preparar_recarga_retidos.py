# -*- coding: utf-8 -*-
r"""Prepara recarga SEGURA exclusivamente de Retidos, em datas especificas.

Apenas o indicador retidos de public.retidos_retidos_detalhe sera excluido,
DEPOIS de gerar backup CSV.GZ e checar contagem. Retidos, Outlet e outros
indicadores nao sao alterados. Limpa APENAS checkpoints retidos nas datas.

Uso:
  python preparar_recarga_retidos.py --inicio 2026-11-23 --fim 2026-11-29
  python preparar_recarga_retidos.py --inicio 2026-11-23 --fim 2026-11-29 --aplicar

NAO executar --aplicar sem os XLSX CORRIGIDOS contendo colunas A/C/D/N/U/V
para todos os dias que serao recarregados. A previa nao modifica nada.
"""
from __future__ import annotations

import argparse
import getpass
import gzip
import json
import os
import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONTROL = ROOT / "dados" / "controle_importacao_tres_fontes.json"
TABLE = "public.retidos_retidos_detalhe"
FILTRO = "indicador = 'retidos' AND data >= %s::date AND data <= %s::date"


def conectar():
    import psycopg
    host = os.getenv("JT_DB_HOST", "192.168.56.10")
    port = int(os.getenv("JT_DB_PORT", "5432"))
    db = os.getenv("JT_DB_NAME", "jt_indicadores")
    user = os.getenv("JT_DB_USER", "jt_app")
    password = os.getenv("JT_DB_PASSWORD") or getpass.getpass(
        f"Senha PostgreSQL de {user}@{host}/{db}: "
    )
    return psycopg.connect(
        host=host, port=port, dbname=db, user=user, password=password,
        connect_timeout=12, options="-c statement_timeout=0"
    )


def contagens(cur, inicio, fim):
    cur.execute(
        f"SELECT data::date::text, COUNT(*)::bigint "
        f"FROM {TABLE} WHERE {FILTRO} "
        "GROUP BY data::date ORDER BY data::date",
        (inicio, fim),
    )
    return {str(dia): int(n) for dia, n in cur.fetchall()}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--inicio", required=True)
    ap.add_argument("--fim", required=True)
    ap.add_argument("--aplicar", action="store_true",
                    help="Faz backup e apaga APENAS Retidos do periodo.")
    args = ap.parse_args()

    d1 = date.fromisoformat(args.inicio)
    d2 = date.fromisoformat(args.fim)
    if d1 > d2 or (d2-d1).days > 90:
        ap.error("Informe datas validas em um periodo de ate 91 dias.")
    dias = set()
    d = d1
    while d <= d2:
        dias.add(d.isoformat())
        d += timedelta(days=1)

    if not CONTROL.is_file():
        raise RuntimeError(
            f"Checkpoint nao encontrado: {CONTROL}. "
            "Nao iniciar recarga sem revisar o estado local."
        )
    state = json.loads(CONTROL.read_text(encoding="utf-8-sig"))
    if not isinstance(state.get("cargas"), dict):
        raise RuntimeError("Checkpoint invalido. Nenhum dado alterado.")
    selecionados = sorted(
        k for k in state["cargas"]
        if k.endswith("|retidos") and k.split("|")[0] in dias
    )

    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database(), current_user")
            db, user = cur.fetchone()
            if db != "jt_indicadores":
                raise RuntimeError("Banco inesperado; exclusao bloqueada.")
            antes = contagens(cur, args.inicio, args.fim)
            print("BANCO:", db, "USUARIO:", user)
            print("PERIODO:", args.inicio, "a", args.fim)
            print("INDICADOR EXCLUSIVO: retidos (NAO altera retidos/outlet)")
            for dia in sorted(dias):
                print(f"  {dia}: {antes.get(dia, 0):,} registros Retidos")
            esperado = sum(antes.values())
            print(f"TOTAL NO BANCO: {esperado:,} registros")
            print(f"CHECKPOINTS A REABRIR: {', '.join(selecionados) or 'nenhum'}")
            if not args.aplicar:
                print("PREVIA APENAS. Nada foi alterado.")
                return

            if esperado <= 0:
                raise RuntimeError(
                    "Sem registros antigos. Nao e necessario executar DELETE."
                )
            if not selecionados:
                raise RuntimeError(
                    "Sem checkpoints do periodo: bloqueado para nao excluir "
                    "dados que possam ter sido carregados por outro processo."
                )
            datas_com_checkpoint = {k.split("|")[0] for k in selecionados}
            sem_controle = sorted(set(antes) - datas_com_checkpoint)
            if sem_controle:
                raise RuntimeError(
                    "Dias no banco sem checkpoint correspondente: "
                    + ", ".join(sem_controle)
                    + ". Exclusao bloqueada para auditoria."
                )
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            pasta = ROOT / "dados" / "backups_recarga" / f"retidos_{d1}_a_{d2}_{stamp}"
            pasta.mkdir(parents=True, exist_ok=False)
            destino = pasta / f"retidos_{d1}_a_{d2}.csv.gz"
            print("CRIANDO BACKUP ANTES DE EXCLUIR...", flush=True)
            sql = f"COPY (SELECT * FROM {TABLE} WHERE {FILTRO}) TO STDOUT WITH (FORMAT CSV, HEADER TRUE)"
            with gzip.open(destino, "wb", compresslevel=1) as saida:
                with cur.copy(sql, (args.inicio, args.fim)) as cp:
                    for bloco in cp:
                        saida.write(bloco)
            if not destino.is_file() or destino.stat().st_size <= 100:
                raise RuntimeError("Backup inesperadamente pequeno; DELETE bloqueado.")
            (pasta / "manifesto.json").write_text(
                json.dumps(
                    {"indicador": "retidos", "periodo": [args.inicio,args.fim],
                     "linhas": esperado, "backup": destino.name},
                    ensure_ascii=False, indent=2,
                ), encoding="utf-8"
            )
            print("BACKUP OK:", destino, flush=True)
            cur.execute(f"DELETE FROM {TABLE} WHERE {FILTRO}", (args.inicio,args.fim))
            if cur.rowcount != esperado:
                raise RuntimeError(
                    f"Linhas excluidas ({cur.rowcount}) != esperado ({esperado}). "
                    "ROLLBACK automatico."
                )
            if sum(contagens(cur, args.inicio, args.fim).values()) != 0:
                raise RuntimeError("Ainda existem registros Retidos. ROLLBACK.")
            conn.commit()

    # Somente apos COMMIT: copia e libera checkpoints Retidos.
    backup_checkpoint = pasta / CONTROL.name
    shutil.copy2(CONTROL, backup_checkpoint)
    for k in selecionados:
        del state["cargas"][k]
    tmp = CONTROL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CONTROL)
    print(f"EXCLUSAO CONFIRMADA: {esperado:,} registros do indicador retidos.")
    print("RETIDOS E OUTLET PRESERVADOS. CHECKPOINTS RETIDOS REABERTOS.")
    print("Backup em:", pasta)
    print("Pode executar o importador com os XLSX corrigidos A/B/K/M/N/V.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("ERRO:", exc, file=sys.stderr)
        sys.exit(1)
