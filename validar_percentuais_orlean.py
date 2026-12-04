# -*- coding: utf-8 -*-
r"""Valida cobertura e PREVIA % por volume da nova reconstrucao J&T.

Le apenas PostgreSQL + Gestao publicada; NAO reabre os 20 XLSX, NAO altera
tabelas de producao, NAO publica percentuais ainda.
Uso:
  .\.venv\Scripts\python.exe .\validar_percentuais_orlean.py
"""
from __future__ import annotations

from collections import defaultdict, Counter
from datetime import date
import csv
import getpass
import os
from pathlib import Path
import re
import sys
import unicodedata

import psycopg

PASTA = Path(__file__).resolve().parent / "dados" / "auditoria_do_zero"
CODIGO = re.compile(r"(?<!\d)\d{5,8}(?!\d)")


def normalizar(t):
    s = unicodedata.normalize("NFKD", str(t or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().upper()


def sc_excluido(nome):
    return "DARLEY WALLACE CUNHA QUARESMA" in normalizar(nome) or normalizar(nome) == "DARLEY"


def conectar():
    senha = os.getenv("JT_DB_PASSWORD") or getpass.getpass("Senha PostgreSQL jt_app: ")
    return psycopg.connect(
        host=os.getenv("JT_DB_HOST", "192.168.56.10"),
        port=int(os.getenv("JT_DB_PORT", "5432")),
        dbname=os.getenv("JT_DB_NAME", "jt_indicadores"),
        user=os.getenv("JT_DB_USER", "jt_app"),
        password=senha,
        connect_timeout=12,
        options="-c default_transaction_read_only=on -c statement_timeout=0",
    )


def dimensao(rows):
    por_codigo = {}
    por_nome = defaultdict(set)
    divergentes = set()
    for code, nome, rm, sc, uf in rows:
        code = str(code or "").strip()
        if not code:
            continue
        dado = dict(codigo=code, nome=str(nome or ""), rm=str(rm or ""),
                    sc=str(sc or ""), uf=str(uf or ""))
        if code in por_codigo and por_codigo[code] != dado:
            divergentes.add(code)
        else:
            por_codigo[code] = dado
    for code in divergentes:
        por_codigo.pop(code, None)

    # Ajuste PONTUAL validado na planilha
    # "Gestao de colaboradores_Responsaveis atuais_GP-PA(8).xlsx",
    # aba "Responsaveis atuais", linha 95, enviada em 04/12/2026:
    # F TCM-PA = 961621, S/C FERNANDO SILVA OLIVEIRA, RM ORLEAN,
    # franquia ativa. Nao confundir com TCM-PA = 961471 (desativada).
    codigo_tcm = "961621"
    if codigo_tcm in divergentes:
        raise RuntimeError("F TCM-PA 961621 com gestao duplicada/conflitante.")
    tcm = por_codigo.get(codigo_tcm)
    if tcm is None:
        por_codigo[codigo_tcm] = {
            "codigo": codigo_tcm, "nome": "F TCM-PA",
            "rm": "ORLEAN DA SILVA DO NASCIMENTO",
            "sc": "FERNANDO SILVA OLIVEIRA", "uf": "PA",
        }
        print("GESTAO F TCM-PA: incluidos metadados validados da planilha (base 961621).")
    else:
        if (normalizar(tcm["nome"]).replace(" ", "") != "FTCM-PA"
                or "ORLEAN" not in normalizar(tcm["rm"])):
            raise RuntimeError(
                "F TCM-PA: codigo 961621 publicado com nome/RM diferente "
                f"da planilha enviada: {tcm!r}. Nao foi sobreposto."
            )
        if normalizar(tcm["sc"]) != "FERNANDO SILVA OLIVEIRA":
            print(
                "GESTAO F TCM-PA: na public.jt_gestao_bases o S/C era "
                f"{tcm['sc']!r}; a previa aplicara FERNANDO SILVA OLIVEIRA."
            )
        tcm["sc"] = "FERNANDO SILVA OLIVEIRA"
    for code, d in por_codigo.items():
        n = normalizar(d["nome"])
        if n:
            por_nome[n].add(code)
    orlean = {
        code: d for code, d in por_codigo.items()
        if "ORLEAN" in normalizar(d["rm"]) and not sc_excluido(d["sc"])
    }
    if not orlean:
        raise RuntimeError("Nenhuma base Orlean na public.jt_gestao_bases.")
    return por_codigo, por_nome, orlean, divergentes


def mapear_unidade(unidade, codigo, por_codigo, por_nome, orlean):
    codigo = str(codigo or "").strip()
    unidade = str(unidade or "").strip()
    if codigo:
        if codigo not in por_codigo:
            return None, "codigo_sem_gestao"
        return (codigo, "orlean") if codigo in orlean else (None, "outra_rm")
    encontrados = CODIGO.findall(unidade)
    if len(set(encontrados)) > 1:
        return None, "multiplos_codigos"
    if encontrados:
        candidate = encontrados[0]
        if candidate not in por_codigo:
            return None, "codigo_U_sem_gestao"
        return (candidate, "orlean") if candidate in orlean else (None, "outra_rm")
    iguais = por_nome.get(normalizar(unidade), set())
    if len(iguais) != 1:
        return None, "U_sem_correspondencia" if not iguais else "U_ambiguo"
    candidate = next(iter(iguais))
    return (candidate, "orlean") if candidate in orlean else (None, "outra_rm")


def csv_gravar(path, cabecalhos, linhas):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(cabecalhos)
        writer.writerows(linhas)
    print(f"RELATORIO: {path}")


def main():
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            if cur.fetchone()[0] != "jt_indicadores":
                raise RuntimeError("Banco inesperado.")

            cur.execute(
                "SELECT base_codigo, base_nome, rm, sc, uf "
                "FROM public.jt_gestao_bases"
            )
            por_codigo, por_nome, orlean, divergentes = dimensao(cur.fetchall())
            print(
                f"GESTAO PUBLICADA: {len(por_codigo)} bases validas; "
                f"{len(orlean)} Orlean; {len(divergentes)} conflitos.", flush=True
            )

            cur.execute(
                "SELECT MIN(data), MAX(data), COUNT(*) "
                "FROM jt_reconstrucao.volume_diario"
            )
            data_inicio, data_fim, linhas_vol = cur.fetchone()
            if not data_inicio or not data_fim:
                raise RuntimeError("Volumetria nova vazia.")
            print(f"VOLUME: {data_inicio} a {data_fim} | {linhas_vol} bases-dia.", flush=True)

            cur.execute(
                "SELECT data, base_codigo, coletada, saida_entrega "
                "FROM jt_reconstrucao.volume_diario "
                "WHERE data BETWEEN %s AND %s",
                (data_inicio, data_fim)
            )
            volume = {
                (str(d), str(c)): int(j)+int(m)
                for d, c, j, m in cur.fetchall()
            }

            # Desagregar apenas unidades distintas e dias, NUNCA cada remessa
            # para a memoria local. O PostgreSQL faz um GROUP BY.
            print("CONFERINDO SEM MOV POR DATA/UNIDADE (somente SELECT)...", flush=True)
            cur.execute(
                "SELECT data, unidade_responsavel, base_codigo, "
                "COUNT(*)::bigint, "
                "COUNT(*) FILTER (WHERE ultima_movimentacao IS NOT NULL "
                "AND data - ultima_movimentacao >= 4)::bigint, "
                "COUNT(*) FILTER (WHERE ultima_movimentacao IS NULL)::bigint "
                "FROM jt_reconstrucao.sem_mov "
                "WHERE data BETWEEN %s AND %s "
                "GROUP BY data, unidade_responsavel, base_codigo",
                (data_inicio, data_fim)
            )
            sem_mov = defaultdict(lambda: [0, 0])
            sem_datas_carregadas = set()
            pendencias = Counter()
            sem_mapeadas = 0
            sem_total = 0
            sem_sem_aging = 0
            for dt, unidade, codigo, total, quatro, sem_age in cur:
                sem_datas_carregadas.add(str(dt))
                sem_total += int(total)
                sem_sem_aging += int(sem_age)
                base, motivo = mapear_unidade(
                    unidade, codigo, por_codigo, por_nome, orlean
                )
                if base:
                    k = (str(dt), base)
                    sem_mov[k][0] += int(total)
                    sem_mov[k][1] += int(quatro)
                    sem_mapeadas += int(total)
                else:
                    pendencias[(motivo, str(unidade or ""), str(codigo or ""))] += int(total)

            print("CONFERINDO RETIDOS POR DATA/BASE (somente SELECT)...", flush=True)
            cur.execute(
                "SELECT data, base_codigo, COUNT(*)::bigint, "
                "COUNT(*) FILTER (WHERE atraso_dias >= 4)::bigint "
                "FROM jt_reconstrucao.retidos "
                "WHERE data BETWEEN %s AND %s GROUP BY data, base_codigo",
                (data_inicio, data_fim)
            )
            retidos = defaultdict(lambda: [0, 0])
            ret_datas_carregadas = set()
            ret_total = 0
            ret_mapeadas = 0
            ret_pendencias = Counter()
            for dt, codigo, total, quatro in cur:
                ret_datas_carregadas.add(str(dt))
                ret_total += int(total)
                codigo = str(codigo or "")
                if codigo in orlean:
                    retidos[(str(dt), codigo)][0] += int(total)
                    retidos[(str(dt), codigo)][1] += int(quatro)
                    ret_mapeadas += int(total)
                elif codigo in por_codigo:
                    ret_pendencias["outra_rm"] += int(total)
                else:
                    ret_pendencias["codigo_sem_gestao"] += int(total)

    # Os calculos abaixo so usam agregados, sem fazer consultas adicionais.
    rows = []
    por_sc = defaultdict(lambda: [0, 0, 0, 0, 0, 0, 0, 0])
    ausente = Counter()
    volumes_orlean = 0
    for (dt, code), den in sorted(volume.items()):
        if code not in orlean:
            continue
        volumes_orlean += den
        g = orlean[code]
        sm = sem_mov.get((dt, code))
        rt = retidos.get((dt, code))
        # O arquivo nacional completo existe para o dia: ausencia de linha
        # dessa base significa ZERO remessas, nao "sem snapshot".
        # Se o dia inteiro nao foi carregado, a taxa fica em branco.
        if sm is None:
            if dt in sem_datas_carregadas:
                sm = [0, 0]
                ausente["sem_mov_zero_remessas_base_dia"] += 1
            else:
                ausente["sem_mov_dia_nao_carregado"] += 1
        if rt is None:
            if dt in ret_datas_carregadas:
                rt = [0, 0]
                ausente["retidos_zero_remessas_base_dia"] += 1
            else:
                ausente["retidos_dia_nao_carregado"] += 1
        if den == 0:
            ausente["volume_zerado"] += 1
        # Nunca converter data ausente ou volume zero em taxa zero.
        sm_pct = round(sm[1] * 100 / den, 4) if sm is not None and den else ""
        rt_pct = round(rt[1] * 100 / den, 4) if rt is not None and den else ""
        rows.append([
            dt, code, g["nome"], g["sc"], g["rm"], den,
            sm[0] if sm else "", sm[1] if sm else "", sm_pct,
            rt[0] if rt else "", rt[1] if rt else "", rt_pct,
            "PREVIA, SEM EXCLUSAO DE ARBITRAGENS",
        ])
        chave = (g["sc"],)
        v = por_sc[chave]
        v[0] += den
        if sm is not None and den:
            v[1] += sm[1]
            v[2] += den
            v[3] += 1
        if rt is not None and den:
            v[4] += rt[1]
            v[5] += den
            v[6] += 1
        v[7] += 1

    resumo_sc = []
    for (sc,), v in sorted(por_sc.items()):
        resumo_sc.append([
            sc, v[7], v[0],
            v[1], v[2], round(v[1]*100/v[2], 4) if v[2] else "",
            v[3], v[4], v[5], round(v[4]*100/v[5], 4) if v[5] else "",
            v[6], "PREVIA - NAO OFICIAL",
        ])
    csv_gravar(PASTA / "previa_percentuais_orlean_base_dia.csv", [
        "data", "base_codigo", "base_nome", "sc", "rm",
        "volume_j_mais_m", "sem_mov_snapshot", "sem_mov_4mais",
        "percentual_sem_mov_previa", "retidos_snapshot", "retidos_4mais",
        "percentual_retidos_previa", "status",
    ], rows)
    csv_gravar(PASTA / "previa_percentuais_orlean_por_sc.csv", [
        "sc", "bases_dia_com_volume", "volume_total",
        "sem_mov_4mais", "volume_com_snapshot_sem_mov", "pct_sem_mov_previa",
        "bases_dia_com_sem_mov", "retidos_4mais",
        "volume_com_snapshot_retidos", "pct_retidos_previa",
        "bases_dia_com_retidos", "status",
    ], resumo_sc)
    csv_gravar(
        PASTA / "pendencias_unidades_sem_mov.csv",
        ["motivo", "unidade_U", "codigo_extraido", "remessas_snapshot"],
        [
            [motivo, unidade, codigo, qtd]
            for (motivo, unidade, codigo), qtd
            in pendencias.most_common()
        ],
    )
    print("\nRESUMO DA VALIDACAO (NAO EH KPI FINAL)")
    print(f"  Sem Mov nacional/periodo: {sem_total:,} snapshots")
    print(f"  Sem Mov mapeado ao Orlean: {sem_mapeadas:,} snapshots")
    print(f"  Sem Mov sem aging: {sem_sem_aging:,}")
    print(f"  Retidos nacional/periodo: {ret_total:,} snapshots")
    print(f"  Retidos mapeados ao Orlean: {ret_mapeadas:,} snapshots")
    print(f"  Volume J+M das bases Orlean: {volumes_orlean:,}")
    print(f"  Bases-dia Orlean com volume: {len(rows):,}")
    print("  Cobertura dos snapshots por dia:", dict(ausente))
    print("  Dias nacionais com Sem Mov:", sorted(sem_datas_carregadas))
    print("  Dias nacionais com Retidos:", sorted(ret_datas_carregadas))
    print("  Retidos fora da dimensao:", dict(ret_pendencias))
    print("  Unidades Sem Mov fora do recorte:", dict(
        Counter({motivo: sum(v for (m, _, _), v in pendencias.items() if m == motivo)
                 for motivo, _, _ in pendencias})
    ))
    print("\nATENCAO: pending matching of missing U, confirmar datas Retidos,")
    print("e excluir arbitragens finalizadas antes de publicar percentual oficial.")
    print("NENHUMA TABELA ALTERADA. NENHUM XLSX REPROCESSADO.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERRO: {exc}", file=sys.stderr, flush=True)
        sys.exit(1)
