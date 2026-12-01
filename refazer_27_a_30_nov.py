# -*- coding: utf-8 -*-
"""Reprocessamento controlado dos dados de 27 a 30/11/2026.

Somente: public.sem_mov_retidos_detalhe (sem_mov/retidos) e
public.jt_outlet_volume_diario. Mantem registro de backup CSV.GZ para
restauracao, apaga apenas o intervalo pedido e remove os checkpoints locais.

Uso:
    python refazer_27_a_30_nov.py                 # conferencia (somente leitura)
    python refazer_27_a_30_nov.py --aplicar       # backup + exclusao no PostgreSQL
Depois de concluido:
    python importar_tres_auto.py --dry-run
    python importar_tres_auto.py --lote 500

ATENCAO: exige acesso direto ao PostgreSQL da VM e permissoes DELETE.
O arquivo de checkpoint e alterado somente apos o COMMIT no banco.
"""
from __future__ import annotations

import argparse
import getpass
import gzip
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONTROL = ROOT / "dados" / "controle_importacao_tres_fontes.json"
START, END = "2026-11-27", "2026-11-30"
KINDS = ("sem_mov", "retidos")
TABLES = ("sem_mov_retidos_detalhe", "jt_outlet_volume_diario")


def connect_db():
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError(
            "psycopg nao instalado na .venv. Execute: "
            '.\\.venv\\Scripts\\python.exe -m pip install "psycopg[binary]"'
        ) from exc

    host = os.getenv("JT_DB_HOST", "192.168.56.10")
    port = int(os.getenv("JT_DB_PORT", "5432"))
    dbname = os.getenv("JT_DB_NAME", "jt_indicadores")
    user = os.getenv("JT_DB_USER", "jt_app")
    password = os.getenv("JT_DB_PASSWORD") or getpass.getpass(
        f"Senha PostgreSQL de {user}@{host}/{dbname}: "
    )
    return psycopg.connect(
        host=host, port=port, dbname=dbname, user=user,
        password=password, connect_timeout=12,
        options="-c statement_timeout=0"
    )


def sql_filtro(table):
    if table == TABLES[0]:
        return "data >= %s::date AND data <= %s::date AND indicador IN ('sem_mov', 'retidos')"
    if table == TABLES[1]:
        # jt_outlet_volume_diario.data e TEXT no banco existente.
        # ISO YYYY-MM-DD permite comparacao cronologica como texto,
        # preservando o indice e sem usar casts da coluna.
        return "data >= %s::text AND data <= %s::text"
    raise ValueError(f"Tabela nao permitida: {table}")


def contagens(cur):
    result = {}
    for table in TABLES:
        filtro = sql_filtro(table)
        cur.execute(
            f"SELECT data::date::text, COUNT(*)::bigint "
            f"FROM public.{table} WHERE {filtro} "
            "GROUP BY data::date ORDER BY data::date",
            (START, END),
        )
        result[table] = {str(d): int(n) for d, n in cur.fetchall()}
    return result


def salvar_backup(cur, folder: Path, contagem):
    folder.mkdir(parents=True, exist_ok=False)
    folder_stat = {}
    for table in TABLES:
        destino = folder / f"{table}_{START}_a_{END}.csv.gz"
        sql = (
            f"COPY (SELECT * FROM public.{table} "
            f"WHERE {sql_filtro(table)}) TO STDOUT WITH (FORMAT CSV, HEADER TRUE)"
        )
        # COPY STREAMING. Os registros nao sao carregados em memoria.
        with gzip.open(destino, "wb", compresslevel=1) as saida:
            with cur.copy(sql, (START, END)) as cp:
                for bloco in cp:
                    saida.write(bloco)
        if not destino.is_file() or destino.stat().st_size == 0:
            raise RuntimeError(f"Backup vazio/ausente: {destino}")
        folder_stat[table] = {
            "arquivo": destino.name,
            "bytes_comprimidos": destino.stat().st_size,
            "linhas_esperadas": sum(contagem[table].values()),
        }
        print(f"BACKUP OK: {destino.name} "
              f"({folder_stat[table]['bytes_comprimidos']:,} bytes)", flush=True)
    return folder_stat


def limpar_controle(folder: Path):
    if not CONTROL.is_file():
        raise RuntimeError(
            f"Checkpoint nao encontrado: {CONTROL}. O banco pode ja ter sido "
            "limpo. Nao importe antes de restaurar/validar o controle."
        )
    state = json.loads(CONTROL.read_text(encoding="utf-8-sig"))
    if not isinstance(state.get("cargas"), dict):
        raise RuntimeError("Formato do controle de importacao inesperado.")
    backup = folder / CONTROL.name
    shutil.copy2(CONTROL, backup)
    dias = {"2026-11-27", "2026-11-28", "2026-11-29", "2026-11-30"}
    removidas = []
    for chave in list(state["cargas"]):
        partes = chave.split("|")
        if len(partes) == 2 and partes[0] in dias and partes[1] in (
            "sem_mov", "retidos", "outlet"
        ):
            removidas.append(chave)
            del state["cargas"][chave]
    temporario = CONTROL.with_suffix(".json.tmp")
    temporario.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temporario.replace(CONTROL)
    print("CHECKPOINTS REABERTOS:", ", ".join(sorted(removidas)) or "nenhum")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--aplicar", action="store_true",
                    help="Exporta backup, apaga 27-30/11 e libera checkpoints.")
    args = ap.parse_args()

    if not CONTROL.exists():
        raise RuntimeError(f"Controle nao encontrado: {CONTROL}")
    state = json.loads(CONTROL.read_text(encoding="utf-8-sig"))
    if not isinstance(state.get("cargas"), dict):
        raise RuntimeError("Controle local invalido. Nenhuma exclusao realizada.")

    with connect_db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database(), current_user")
            db, user = cur.fetchone()
            if db != "jt_indicadores":
                raise RuntimeError(f"Banco incorreto: {db!r}. Esperado jt_indicadores.")
            print(f"BANCO: {db} | USUARIO: {user}")
            print(f"PERIODO EXCLUSIVO: {START} a {END}")
            atual = contagens(cur)
            for table, dias in atual.items():
                print(table + ":")
                for dia in (START, "2026-11-28", "2026-11-29", END):
                    print(f"  {dia}: {dias.get(dia, 0):,} linhas")
                print("  TOTAL:", f"{sum(dias.values()):,}")
            if not args.aplicar:
                print("PREVIA APENAS. Nenhum registro excluido.")
                return

            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            folder = ROOT / "dados" / "backups_recarga" / f"recarga_{stamp}"
            print("GERANDO BACKUP ANTES DE QUALQUER DELETE...", flush=True)
            detalhes = salvar_backup(cur, folder, atual)
            manifesto = {
                "periodo": [START, END], "banco": db, "usuario": user,
                "contagens": atual, "arquivos": detalhes,
                "criado_em": datetime.now().isoformat(),
            }
            (folder / "manifesto.json").write_text(
                json.dumps(manifesto, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )
            print(f"BACKUPS SALVOS: {folder}")
            # Mantem um unico transaction scope para ambas as tabelas.
            removidos = {}
            for table in TABLES:
                cur.execute(
                    f"DELETE FROM public.{table} WHERE {sql_filtro(table)}",
                    (START, END)
                )
                removidos[table] = cur.rowcount
                esperados = sum(atual[table].values())
                if removidos[table] != esperados:
                    raise RuntimeError(
                        f"DELETE inconsistente em {table}: "
                        f"{removidos[table]} removidos vs {esperados} esperados."
                    )
            depois = contagens(cur)
            if any(sum(v.values()) for v in depois.values()):
                raise RuntimeError(f"Restaram registros no intervalo: {depois}")
            conn.commit()
            print("EXCLUSAO CONFIRMADA NO POSTGRESQL:", removidos)
            print("Backup permanece preservado em:", folder)
            limpar_controle(folder)
            print("PRONTO PARA REIMPORTAR 27 A 30/11 COM O IMPORTADOR ATUALIZADO.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        sys.exit(1)
