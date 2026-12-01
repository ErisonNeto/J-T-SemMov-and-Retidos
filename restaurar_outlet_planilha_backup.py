# -*- coding: utf-8 -*-
"""Reconstrói um XLSX Outlet usando SOMENTE as 440 linhas reais do backup.

Não cria números nem se conecta ao PostgreSQL. Executar antes de
importar_tres_auto.py para voltar a publicar a volumetria de 27-30/11.

Uso:
  python restaurar_outlet_planilha_backup.py
  python restaurar_outlet_planilha_backup.py --origem C:\caminho\backup.csv.gz
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from openpyxl import Workbook

ROOT = Path(__file__).resolve().parent
DADOS = ROOT / "dados"
PADRAO = (
    DADOS / "backups_recarga" / "recarga_20261201_143452"
    / "jt_outlet_volume_diario_2026-11-27_a_2026-11-30.csv.gz"
)
DESTINO = (
    DADOS
    / "Análise do volume de negócios do outlet (novo)(Resumo)"
      "RECUPERADO_BACKUP_20261127_20261130.xlsx"
)
ESPERADOS = {
    "2026-11-27": 112,
    "2026-11-28": 110,
    "2026-11-29": 107,
    "2026-11-30": 111,
}
CAMPOS = {"data", "base_codigo", "coletada", "saida_entrega"}


def inteiro(value: str, campo: str) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{campo} nao e inteiro: {value!r}") from exc
    if n < 0:
        raise ValueError(f"{campo} negativo: {value!r}")
    return n


def carregar(arquivo: Path):
    if not arquivo.is_file():
        raise FileNotFoundError(
            f"Backup nao encontrado: {arquivo}. Verifique o caminho exato "
            "do backup exibido apos EXCLUSAO CONFIRMADA."
        )
    rows = []
    chaves = set()
    contagens = Counter()
    with gzip.open(arquivo, "rt", encoding="utf-8-sig", newline="") as f:
        leitor = csv.DictReader(f)
        if not leitor.fieldnames or not CAMPOS.issubset(leitor.fieldnames):
            raise ValueError(
                f"CSV sem colunas obrigatorias. Encontradas: {leitor.fieldnames!r}"
            )
        for i, raw in enumerate(leitor, 2):
            dt = (raw.get("data") or "").strip()
            code = (raw.get("base_codigo") or "").strip()
            if dt not in ESPERADOS:
                raise ValueError(
                    f"Linha {i}: data fora de 27-30/11/2026: {dt!r}"
                )
            date.fromisoformat(dt)
            if not code:
                raise ValueError(f"Linha {i}: base_codigo vazio")
            chave = (dt, code)
            if chave in chaves:
                raise ValueError(f"Linha {i}: duplicata {chave!r}")
            chaves.add(chave)
            j = inteiro(raw.get("coletada"), "coletada")
            m = inteiro(raw.get("saida_entrega"), "saida_entrega")
            rows.append((dt, code, j, m))
            contagens[dt] += 1
    if dict(contagens) != ESPERADOS:
        raise RuntimeError(
            f"Backup com contagens inesperadas: {dict(contagens)}. "
            f"Esperado: {ESPERADOS}. Nenhuma planilha criada."
        )
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origem", type=Path, default=PADRAO)
    args = parser.parse_args()

    if DESTINO.exists():
        raise FileExistsError(
            f"Planilha de recuperacao ja existe: {DESTINO}. "
            "Nao sobrescrever; confira antes de reexecutar."
        )
    linhas = carregar(args.origem)
    sha = hashlib.sha256(args.origem.read_bytes()).hexdigest()

    wb = Workbook(write_only=True)
    ws = wb.create_sheet("sheet0")
    cab = [""] * 14
    cab[0] = "Data"
    cab[9] = "Código da base"
    cab[10] = "Quantidade coletada"
    cab[13] = "Saída para entrega"
    ws.append(cab)

    for dia, codigo, j, m in sorted(linhas):
        values = [None] * 14
        values[0] = dia
        values[9] = codigo
        values[10] = j
        values[13] = m
        ws.append(values)

    DADOS.mkdir(exist_ok=True)
    temp = DESTINO.with_name(DESTINO.stem + ".tmp.xlsx")
    if temp.exists():
        raise FileExistsError(f"Arquivo temporario ja existe: {temp}")
    try:
        wb.save(temp)
        temp.replace(DESTINO)
    finally:
        if temp.exists():
            temp.unlink()
    print("ORIGEM: Backup PostgreSQL real (nao uma nova exportacao JMS)")
    print("BACKUP SHA256:", sha)
    for dia in ESPERADOS:
        print(f"  {dia}: {ESPERADOS[dia]} bases-dia")
    print("TOTAL: 440 bases-dia restauradas em XLSX")
    print("ARQUIVO:", DESTINO)
    print("Nenhum registro foi alterado no PostgreSQL.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("ERRO:", exc, file=sys.stderr)
        sys.exit(1)
