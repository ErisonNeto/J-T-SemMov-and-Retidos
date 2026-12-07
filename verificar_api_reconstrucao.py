# -*- coding: utf-8 -*-
r"""Verificacao read-only da visibilidade da fonte reconstruida na JT API.

Uso na VM J&T:
  .\.venv\Scripts\python.exe .\verificar_api_reconstrucao.py

Sem alterar Render, GitHub, schema ou dados. Nao compartilhar credenciais no chat.
"""
from __future__ import annotations

import getpass
import os
import sys
import requests

from preparar_fonte_painel import conectar
from arquivos import _API_URL, _API_KEY, _extrair_linhas

SQL = """
 SELECT indicador, COUNT(*)::bigint AS linhas,
        COALESCE(SUM(pedidos), 0)::bigint AS pedidos,
        COUNT(*) FILTER (WHERE pedidos = 0)::bigint AS pedidos_zero,
        COUNT(DISTINCT data)::bigint AS dias
 FROM jt_reconstrucao.painel_detalhe_v1
 GROUP BY indicador
 ORDER BY indicador
"""
CAMPOS = ("indicador", "linhas", "pedidos", "pedidos_zero", "dias")


def normalizar(rows):
    saida = {}
    for r in rows:
        if isinstance(r, dict):
            nome = r.get("indicador")
            valores = [r.get(c) for c in CAMPOS[1:]]
        elif isinstance(r, (tuple, list)) and len(r) == len(CAMPOS):
            nome, *valores = r
        else:
            raise ValueError("Formato de resposta inesperado")
        if nome not in ("sem_mov", "retidos") or any(v is None for v in valores):
            raise ValueError("Indicador/dados incorretos na resposta")
        saida[str(nome)] = tuple(int(v) for v in valores)
    if set(saida) != {"sem_mov", "retidos"}:
        raise ValueError("Fonte incompleta (esperado Sem Mov e Retidos)")
    return saida


def executar():
    with conectar() as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(SQL)
            local = normalizar(cur.fetchall())

    print("POSTGRESQL VM (fonte local materializada):")
    for ind, item in local.items():
        print(f"  {ind}: linhas={item[0]:,}, pedidos={item[1]:,}, "
              f"zeros={item[2]:,}, dias={item[3]}")
    key = os.getenv("JT_API_KEY", "").strip() or _API_KEY
    if not key:
        key = getpass.getpass("Chave de acesso JT API (nao aparece): ").strip()
    if not key:
        raise RuntimeError("JT_API_KEY ausente: nao e possivel testar JT API.")
    print(f"Testando permissao de SELECT via JT API: {_API_URL}/query")
    try:
        with requests.Session() as session:
            session.headers.update({"Accept-Encoding": "identity"})
            resp = session.post(
                f"{_API_URL}/query",
                headers={"X-API-Key": key, "Content-Type": "application/json"},
                json={"sql": SQL, "params": []},
                timeout=70,
            )
    except requests.RequestException as e:
        raise RuntimeError("Sem conexao a JT API. Verificar rede/URL.") from e
    if not resp.ok:
        raise RuntimeError(
            f"JT API respondeu HTTP {resp.status_code}. "
            "Verifique se a JT API permite SELECT no schema jt_reconstrucao "
            "e na materialized view painel_detalhe_v1."
        )
    remoto = normalizar(_extrair_linhas(resp.json()))
    print("JT API (somente SELECT):")
    for ind, item in remoto.items():
        print(f"  {ind}: linhas={item[0]:,}, pedidos={item[1]:,}, "
              f"zeros={item[2]:,}, dias={item[3]}")
    if remoto != local:
        raise RuntimeError("DIVERGENCIA entre PostgreSQL VM e JT API. NAO ATIVAR.")
    print("VERIFICACAO OK: JT API enxerga os mesmos agregados da VM.")
    print("AVISO: datas de Retidos ainda nao foram homologadas com o JMS.")
    print("NENHUM DEPLOY REALIZADO; JT_DATA_SOURCE continua legado.")


if __name__ == "__main__":
    try:
        executar()
    except Exception as exc:
        print(f"FALHOU: {exc}", file=sys.stderr)
        sys.exit(1)
