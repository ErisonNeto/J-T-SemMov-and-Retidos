# -*- coding: utf-8 -*-
r"""Auditoria somente leitura dos arquivos JMS para reconstrucao do zero.

Varre os XLSX originais de Sem Mov e Retidos sem carregar pandas ou openpyxl,
e grava resumo CSV, relatorio de cabecalhos e contagem de remessas unicas.
O SQLite e criado SOMENTE dentro da pasta de auditoria, nunca na VM/JT API.

Exemplo:
  python auditar_fontes_novas.py --entrada "%USERPROFILE%\Downloads" --filtro 20261203

NÃO altera PostgreSQL, Render, planilhas nem checkpoints.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
import tempfile
import shutil
import zlib

TIPOS = {"monitoramento de movimentacao em tempo real": "sem_mov",
         "estatistica de itens retidos na base": "retidos"}
LETRAS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
CEL = re.compile(r"^([A-Z]+)\d+$")
SHEET = re.compile(r"^xl/worksheets/sheet\d+\.xml$")
DATE_BASE = date(1899, 12, 30)


def norm(v):
    s = unicodedata.normalize("NFKD", str(v or "").lower())
    return " ".join("".join(c for c in s if not unicodedata.combining(c)).split())


def tipo(nome):
    key = norm(nome)
    for prefixo, t in TIPOS.items():
        if key.startswith(prefixo):
            return t
    return None


def fmt_date(value):
    v = str(value or "").strip()
    if not v:
        return ""
    for p in ("%d/%m/%Y", "%Y-%m-%d", "%d/%m/%Y %H:%M:%S",
              "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(v, p).date().isoformat()
        except ValueError:
            pass
    try:
        n = float(v)
        if 20000 <= n <= 80000:
            return (DATE_BASE + timedelta(days=int(n))).isoformat()
    except (ValueError, OverflowError):
        pass
    return ""


def compart_strings(z):
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    out = []
    with z.open("xl/sharedStrings.xml") as f:
        for _, node in ET.iterparse(f, events=("end",)):
            if node.tag == NS + "si":
                out.append("".join(node.itertext()))
                node.clear()
    return out


def ler_celula(cell, strings):
    t = cell.get("t", "")
    if t == "inlineStr":
        inn = cell.find(NS + "is")
        return "".join(inn.itertext()) if inn is not None else ""
    v = cell.find(NS + "v")
    if v is None or v.text is None:
        return ""
    if t == "s":
        try:
            return strings[int(v.text)]
        except (ValueError, IndexError):
            return ""
    return v.text


def linhas_xlsx(z, sheet, strings):
    with z.open(sheet) as f:
        it = ET.iterparse(f, events=("start", "end"))
        _, root = next(it)
        nr = 0
        for event, elem in it:
            if event != "end" or elem.tag != NS + "row":
                continue
            nr += 1
            vals = {}
            for cell in elem.findall(NS + "c"):
                match = CEL.match(cell.get("r", ""))
                if match:
                    col = match.group(1)
                    vals[col] = ler_celula(cell, strings)
            yield nr, vals
            elem.clear()
            if nr % 3000 == 0:
                root.clear()


def eh_cabecalho(tipo_, row):
    if tipo_ == "sem_mov":
        return "data" in norm(row.get("A")) and "remessa" in norm(row.get("B"))
    return ("remessa" in norm(row.get("A"))
            and "base" in norm(row.get("C"))
            and "base" in norm(row.get("D")))


def valores_obrigatorios(tipo_, row):
    if tipo_ == "sem_mov":
        return {
            "data_A": fmt_date(row.get("A")),
            "remessa": str(row.get("B") or "").strip(),
            "unidade_U": str(row.get("U") or "").strip(),
            "aging_N": str(row.get("N") or "").strip(),
        }
    return {
        "remessa": str(row.get("A") or "").strip(),
        "base_nome_C": str(row.get("C") or "").strip(),
        "base_codigo_D": str(row.get("D") or "").strip(),
        "prevista_N": fmt_date(row.get("N")),
    }


def montar_banco(conn):
    conn.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=NORMAL;
        CREATE TABLE IF NOT EXISTS unicos_globais(
            indicador TEXT NOT NULL,
            remessa TEXT NOT NULL,
            PRIMARY KEY(indicador, remessa)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS unicos_arquivo(
            arquivo TEXT NOT NULL,
            remessa TEXT NOT NULL,
            PRIMARY KEY(arquivo, remessa)
        ) WITHOUT ROWID;
    """)


def auditar_arquivo(path, conn, nome_exibicao=None):
    nome_exibicao = nome_exibicao or path.name
    tipo_ = tipo(Path(nome_exibicao.split(' :: ')[-1]).name)
    result = {
        "indicador": tipo_, "arquivo": nome_exibicao,
        "tamanho_mb": round(path.stat().st_size / (1024 * 1024), 2),
        "abas": 0, "linhas": 0, "remessas_validas": 0,
        "duplicadas_no_arquivo": 0, "remessas_vazias": 0,
        "sem_unidade_U": 0, "sem_aging_N": 0,
        "sem_codigo_D": 0, "sem_data_prevista_N": 0,
        "datas_A": Counter(), "cabecalhos": [], "avisos": [],
    }
    if tipo_ is None:
        result["avisos"].append("Nome nao corresponde a Sem Mov ou Retidos.")
        return result

    conn.execute("DELETE FROM unicos_arquivo WHERE arquivo = ?", (nome_exibicao,))
    with zipfile.ZipFile(path) as z:
        strings = compart_strings(z)
        sheets = sorted(x for x in z.namelist() if SHEET.match(x))
        for sheet in sheets:
            cabecalho = None
            lidas_aba = 0
            for nr, vals in linhas_xlsx(z, sheet, strings):
                if cabecalho is None and nr <= 20:
                    if eh_cabecalho(tipo_, vals):
                        cabecalho = vals
                        result["cabecalhos"].append(
                            {"aba": sheet, "linha": nr,
                             "campos": {k: str(v or "") for k, v in vals.items()}}
                        )
                        result["abas"] += 1
                    continue
                if cabecalho is None:
                    # Aba nao-elegivel (pivot/guia/relatorio), sem somar dados.
                    break
                if not vals or not any(str(x or "").strip() for x in vals.values()):
                    continue
                v = valores_obrigatorios(tipo_, vals)
                numero = v["remessa"]
                result["linhas"] += 1
                lidas_aba += 1
                if result["linhas"] % 100000 == 0:
                    print(
                        f"    PROGRESSO {nome_exibicao}: "
                        f"{result['linhas']:,} linhas conferidas...",
                        flush=True,
                    )
                if not numero:
                    result["remessas_vazias"] += 1
                    continue
                result["remessas_validas"] += 1
                r = conn.execute(
                    "INSERT OR IGNORE INTO unicos_arquivo(arquivo,remessa) VALUES(?,?)",
                    (nome_exibicao, numero),
                )
                if r.rowcount == 0:
                    result["duplicadas_no_arquivo"] += 1
                conn.execute(
                    "INSERT OR IGNORE INTO unicos_globais(indicador,remessa) VALUES(?,?)",
                    (tipo_, numero),
                )
                if tipo_ == "sem_mov":
                    if not v["unidade_U"]:
                        result["sem_unidade_U"] += 1
                    if not v["aging_N"]:
                        result["sem_aging_N"] += 1
                    if v["data_A"]:
                        result["datas_A"][v["data_A"]] += 1
                    else:
                        result["avisos"].append(
                            "Coluna A possui datas vazias/invalidas (conferir)"
                        ) if "Coluna A possui datas vazias/invalidas (conferir)" not in result["avisos"] else None
                else:
                    if not v["base_codigo_D"]:
                        result["sem_codigo_D"] += 1
                    if not v["prevista_N"]:
                        result["sem_data_prevista_N"] += 1
            if cabecalho is not None and lidas_aba == 0:
                result["avisos"].append(sheet + ": cabecalho, mas sem registros")
    result["unicas_no_arquivo"] = conn.execute(
        "SELECT COUNT(*) FROM unicos_arquivo WHERE arquivo=?", (nome_exibicao,)
    ).fetchone()[0]
    return result


def _crc32_arquivo(path):
    """Compara XLSX descompactado ao CRC32 e tamanho guardados pelo ZIP."""
    crc = 0
    with path.open("rb") as stream:
        while True:
            bloco = stream.read(4 * 1024 * 1024)
            if not bloco:
                break
            crc = zlib.crc32(bloco, crc)
    return crc & 0xffffffff


def encontrar_fontes(entrada, filtro, temp):
    """XLSX originais + XLSX de ZIP, sem repetir copias byte a byte.

    A chave de duplicidade usa basename, tamanho real e CRC32 do XLSX,
    equivalente ao checksum registrado no diretorio central do ZIP.
    Em caso de diferenca de conteudo, os dois arquivos sao conservados.
    Sempre prioriza arquivos soltos frente as copias nos ZIPs.
    """
    itens, vistos, duplicados = [], {}, []
    fontes = sorted(
        (x for x in entrada.rglob("*")
         if x.is_file() and not x.name.startswith("~$")
         and x.suffix.lower() in (".xlsx", ".zip")),
        key=lambda x: str(x).casefold(),
    )
    soltos = [x for x in fontes if x.suffix.lower() == ".xlsx"]
    arquivos_zip = [x for x in fontes if x.suffix.lower() == ".zip"]

    for origem in soltos:
        if not tipo(origem.name) or (filtro and filtro not in origem.name):
            continue
        nome = origem.name.casefold()
        chave = (nome, origem.stat().st_size, _crc32_arquivo(origem))
        label = str(origem.relative_to(entrada))
        if chave in vistos:
            duplicados.append((label, vistos[chave]))
            continue
        itens.append((origem, label))
        vistos[chave] = label

    contador = 0
    for origem in arquivos_zip:
        try:
            with zipfile.ZipFile(origem) as z:
                for item in z.infolist():
                    nome = Path(item.filename).name
                    if (item.is_dir() or not nome.lower().endswith(".xlsx")
                        or not tipo(nome) or (filtro and filtro not in nome)):
                        continue
                    label = str(origem.relative_to(entrada)) + " :: " + item.filename
                    if item.file_size > 600 * 1024 * 1024:
                        print("  IGNORADO >600 MiB:", label, flush=True)
                        continue
                    chave = (nome.casefold(), item.file_size, item.CRC)
                    if chave in vistos:
                        duplicados.append((label, vistos[chave]))
                        continue
                    contador += 1
                    destino = temp / f"zip_{contador:05d}.xlsx"
                    # NUNCA usa item.filename como caminho de gravacao:
                    # evita escrita fora da pasta temporaria (ZIP slip).
                    with z.open(item) as fonte, destino.open("wb") as gravar:
                        shutil.copyfileobj(fonte, gravar, length=1024 * 1024)
                    if destino.stat().st_size != item.file_size:
                        raise ValueError(f"Tamanho diferente apos extrair: {label}")
                    itens.append((destino, label))
                    vistos[chave] = label
        except (OSError, zipfile.BadZipFile, RuntimeError, ValueError) as exc:
            print(f"  AVISO ZIP {origem.name}: {exc}", flush=True)

    print(
        f"FONTES UNICAS: {len(itens)} | COPIAS XLSX/ZIP IGNORADAS: "
        f"{len(duplicados)}",
        flush=True,
    )
    for copia, original in duplicados[:12]:
        print(f"  DUPLICATA IGNORADA: {copia} (igual a {original})", flush=True)
    if len(duplicados) > 12:
        print(f"  ... e mais {len(duplicados)-12} copia(s)", flush=True)
    return itens


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--entrada", required=True, help="Pasta com os XLSX baixados do JMS")
    p.add_argument("--filtro", default="20261203",
                   help="Sequencia no nome do arquivo, ex.: 20261203")
    p.add_argument("--saida", default="")
    args = p.parse_args()
    entrada = Path(os.path.expandvars(os.path.expanduser(args.entrada)))
    if not entrada.is_dir():
        p.error(f"Pasta nao encontrada: {entrada}")
    saida = (Path(args.saida) if args.saida
             else Path(__file__).resolve().parent / "dados" / "auditoria_do_zero")
    saida.mkdir(parents=True, exist_ok=True)

    # Recebe XLSX individuais e fontes compactadas; filtra pelo nome
    # do Excel mesmo quando a planilha esta dentro do ZIP.
    temporario = tempfile.TemporaryDirectory(prefix="auditoria_jt_")
    files = encontrar_fontes(entrada, args.filtro, Path(temporario.name))
    if not files:
        raise RuntimeError(
            "Nenhum XLSX Sem Mov/Retidos encontrado. Confira --entrada. "
            "Use --filtro '' para incluir todas as datas."
        )
    print(f"Arquivos selecionados: {len(files)}")
    for caminho, origem in files:
        print("  ", origem, f"({caminho.stat().st_size / (1024*1024):,.1f} MiB)")

    # SQLite de auditoria nao e banco da JT e nao precisa de servidor.
    db = saida / "unicos_auditoria.sqlite"
    if db.exists():
        db.unlink()
    conn = sqlite3.connect(db)
    try:
        montar_banco(conn)
        relatorios = []
        for idx, (f, nome) in enumerate(files, 1):
            print(f"[{idx}/{len(files)}] Lendo {nome}...", flush=True)
            result = auditar_arquivo(f, conn, nome)
            conn.commit()
            relatorios.append(result)
            print(
                f"   Linhas={result['linhas']:,} "
                f"unicas_arquivo={result.get('unicas_no_arquivo', 0):,} "
                f"duplicadas={result['duplicadas_no_arquivo']:,}",
                flush=True,
            )
        totais = dict(conn.execute(
            "SELECT indicador, COUNT(*) FROM unicos_globais GROUP BY indicador"
        ))
        print("REMESSAS UNICAS NOS ARQUIVOS COMBINADOS:", totais)
        with (saida / "cabecalhos_e_auditoria.json").open("w", encoding="utf-8") as arq:
            json.dump({"arquivos": relatorios, "remessas_unicas_globais": totais},
                      arq, indent=2, ensure_ascii=False,
                      default=lambda obj: dict(obj) if isinstance(obj, Counter) else str(obj))
        campos = (
            "indicador", "arquivo", "tamanho_mb", "abas", "linhas",
            "remessas_validas", "unicas_no_arquivo", "duplicadas_no_arquivo",
            "remessas_vazias", "sem_unidade_U", "sem_aging_N",
            "sem_codigo_D", "sem_data_prevista_N", "datas_A", "avisos",
        )
        with (saida / "resumo_arquivos.csv").open("w", encoding="utf-8-sig", newline="") as arq:
            w = csv.DictWriter(arq, fieldnames=campos, delimiter=";")
            w.writeheader()
            for r in relatorios:
                w.writerow({k: json.dumps(r.get(k, ""), ensure_ascii=False)
                            if k in ("datas_A", "avisos") else r.get(k, "")
                            for k in campos})
        print("Relatorio CSV:", saida / "resumo_arquivos.csv")
        print("Cabecalhos e detalhes:", saida / "cabecalhos_e_auditoria.json")
        print("NENHUM DADO FOI ENVIADO AO POSTGRESQL.")
    finally:
        conn.close()
        temporario.cleanup()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("ERRO:", exc, file=sys.stderr)
        sys.exit(1)
