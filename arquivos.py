"""Fonte de dados do dashboard via JT API / PostgreSQL.

O dashboard não acessa o PostgreSQL diretamente. A JT API executa a consulta
agregada e devolve somente o histórico necessário para os gráficos/filtros.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta
from typing import Any

import pandas as pd
import requests

from config import JANELA_EVOLUCAO_DIAS, TIMEZONE
from exclusoes import sc_excluido

DIMENSOES = [
    "indicador", "data", "base_codigo", "base_nome", "uf", "rm", "sc",
    "regional", "aging_label", "aging_valor", "acima_3", "acima_10", "motivo",
]
COLUNAS = DIMENSOES + ["pedidos", "linhas"]

_API_URL = os.getenv("JT_API_URL", "https://jt-api.rockettechbr.com.br").rstrip("/")
_API_KEY = os.getenv("JT_API_KEY", "").strip()
_TIMEOUT = float(os.getenv("JT_API_TIMEOUT", "90"))
_CACHE_SECONDS = max(30, int(os.getenv("JT_API_CACHE_SECONDS", "600")))
_HISTORY_DAYS = max(
    JANELA_EVOLUCAO_DIAS + 9,
    int(os.getenv("JT_HISTORY_DAYS", "45")),
)

# O modo reconstruido so sera utilizado apos ativacao explicita.
# A producao permanece no legado enquanto o novo KPI e homologado.
_DATA_SOURCE = os.getenv("JT_DATA_SOURCE", "legado").strip().lower()
if _DATA_SOURCE not in ("legado", "reconstrucao"):
    raise RuntimeError("JT_DATA_SOURCE deve ser 'legado' ou 'reconstrucao'.")
_DETALHE_TABLE = (
    "jt_reconstrucao.painel_detalhe_v1"
    if _DATA_SOURCE == "reconstrucao" else "public.sem_mov_retidos_detalhe"
)
_VOLUME_TABLE = (
    "jt_reconstrucao.volume_diario"
    if _DATA_SOURCE == "reconstrucao" else "public.jt_outlet_volume_diario"
)

# Confirmados na planilha Gestao de colaboradores GP-PA(8), 04/12/2026.
# F LRJ != LRJ-AP 961446. F NPG-PA ainda sem RM/S/C confirmado.
_OVERRIDES_ORLEAN = {
    "961273": {"base_nome": "F LRJ-AP", "rm": "ORLEAN DA SILVA DO NASCIMENTO",
               "sc": "ALANA OLIVEIRA DO NASCIMENTO", "uf": "AP", "regional": "GP"},
    "961640": {"base_nome": "F CPP-PA", "rm": "ORLEAN DA SILVA DO NASCIMENTO",
               "sc": "ANA BEATRIZ SOARES DA CUNHA", "uf": "PA", "regional": "GP"},
    "961621": {"base_nome": "F TCM-PA", "rm": "ORLEAN DA SILVA DO NASCIMENTO",
               "sc": "FERNANDO SILVA OLIVEIRA", "uf": "PA", "regional": "GP"},
}

_lock = threading.Lock()
_cache_df: pd.DataFrame | None = None
_cache_until = 0.0
_status = {
    "fonte": "PostgreSQL via JT API",
    "sincronizado_em": None,
    "aviso": None,
}


def _headers() -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if _API_KEY:
        headers["X-API-Key"] = _API_KEY
    return headers


def _extrair_linhas(payload: Any) -> list:
    """Extrai as linhas da resposta da JT API, inclusive quando vêm posicionais."""
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        raise ValueError("Resposta inesperada da JT API.")

    for chave in ("rows", "data", "registros", "resultado", "result", "items"):
        valor = payload.get(chave)
        if isinstance(valor, list):
            return valor

    if isinstance(payload.get("data"), dict):
        return _extrair_linhas(payload["data"])

    raise ValueError("A JT API respondeu, mas não retornou uma lista de linhas reconhecível.")


def _dataframe_da_resposta(payload: Any) -> pd.DataFrame:
    rows = _extrair_linhas(payload)
    if not rows:
        return pd.DataFrame(columns=COLUNAS)

    primeira = rows[0]
    if isinstance(primeira, dict):
        df = pd.DataFrame(rows)
    else:
        if not isinstance(primeira, (list, tuple)):
            raise ValueError("Formato de linha inesperado na resposta da JT API.")
        if len(primeira) != len(COLUNAS):
            raise ValueError(
                f"JT API retornou {len(primeira)} colunas por linha; "
                f"o dashboard espera {len(COLUNAS)}."
            )
        df = pd.DataFrame(rows, columns=COLUNAS)

    faltantes = set(COLUNAS) - set(df.columns)
    if faltantes:
        raise ValueError(f"Consulta da JT API sem colunas esperadas: {sorted(faltantes)}")
    return df[COLUNAS].copy()



# Mesma exclusao em resumo agregado e contagem de remessas distintas.
# Status de apelacao/revogacao nunca e excluido.
_FILTRO_ARBITRAGEM_FINAL_SQL = """
AND NOT EXISTS (
    SELECT 1
    FROM public.jt_arbitragem_ocorrencias AS a
    WHERE a.remessa = d.remessa
      AND NULLIF(BTRIM(a.remessa), '') IS NOT NULL
      AND a.tipo IN ('Avaria', 'Extravio', 'PNR')
      AND UPPER(BTRIM(COALESCE(a.status, ''))) IN (
          'PROCESSO ENCERRADO', 'ARBITRAGEM FINALIZADA'
      )
      -- Nao altera um snapshot anterior ao encerramento.
      -- Caso status seja final, mas sem data de fechamento,
      -- elimina a remessa por seguranca, em qualquer data.
      AND (
          NULLIF(LEFT(BTRIM(a.fechada_em::text), 10), '')::date
              <= d.data::date
          OR NULLIF(BTRIM(a.fechada_em::text), '') IS NULL
      )
)
"""

# A materializacao v1 ja aplicou a exclusao de arbitragens finalizadas.
_SQL_EXCLUSAO = "" if _DATA_SOURCE == "reconstrucao" else _FILTRO_ARBITRAGEM_FINAL_SQL
# Pedidos zero no JMS nao apagam a remessa: afetam so o volume.
_CONDICAO_UNICO = (
    "d.pedidos >= 0" if _DATA_SOURCE == "reconstrucao"
    else "COALESCE(d.pedidos, 0) > 0"
)
_CONDICAO_UNICO_SEMANA = (
    "pedidos >= 0" if _DATA_SOURCE == "reconstrucao" else "pedidos > 0"
)
_EXPRESSAO_PEDIDOS_RESUMO = (
    "COALESCE(SUM(d.pedidos), 0)::bigint"
    if _DATA_SOURCE == "reconstrucao"
    else (
        "COUNT(DISTINCT NULLIF(BTRIM(d.remessa), '')) "
        "FILTER (WHERE COALESCE(d.pedidos, 0) > 0)::bigint"
    )
)


def _consultar_resumo() -> pd.DataFrame:
    """Consulta SO as bases de Orlean, e agrega no PostgreSQL.

    Antes, eram agrupadas e transferidas todas as bases do Brasil durante
    45 dias, com 13 dimensoes por linha, e o filtro Orlean era aplicado
    somente no dashboard. Agora a base e filtrada ANTES do GROUP BY.
    A Gestao publicada e a fonte oficial para o S/C (incluindo Johan).
    """
    inicio_perf = time.perf_counter()
    inicio = (datetime.now(TIMEZONE).date() - timedelta(days=_HISTORY_DAYS)).isoformat()

    with requests.Session() as session:
        session.headers.update({"Accept-Encoding": "identity"})

        # Dimensao pequena (cerca de 500 codigos): consulta simples,
        # evitando filtros complexos que podem gerar 500 na JT API.
        gres = session.post(
            f"{_API_URL}/query", headers=_headers(),
            json={
                "sql": (
                    "SELECT base_codigo, base_nome, rm, sc, uf, regional "
                    "FROM public.jt_gestao_bases"
                ),
                "params": [],
            },
            timeout=_TIMEOUT,
        )
        if not gres.ok:
            raise RuntimeError(
                f"JT API Gestao HTTP {gres.status_code}: {gres.text[:400]}"
            )
        gestao = {}
        bases_excluidas = 0
        for row in _extrair_linhas(gres.json()):
            if isinstance(row, dict):
                cod = str(row.get("base_codigo") or "").strip()
                origem = row
            else:
                cols = ("base_codigo", "base_nome", "rm", "sc", "uf", "regional")
                origem = dict(zip(cols, row))
                cod = str(origem.get("base_codigo") or "").strip()
            # F TCM-PA 961621 e do Fernando. Nao alterar TCM-PA 961471.
            if _DATA_SOURCE == "reconstrucao" and cod == "961621":
                nome = str(origem.get("base_nome") or "").upper().replace(" ", "")
                if nome != "FTCM-PA" or "ORLEAN" not in str(origem.get("rm") or "").upper():
                    raise RuntimeError("Gestao 961621 inesperada; nao trocar S/C.")
                origem["sc"] = "FERNANDO SILVA OLIVEIRA"
            if sc_excluido(origem.get("sc")):
                bases_excluidas += 1
                continue
            if cod and "ORLEAN" in str(origem.get("rm") or "").upper():
                gestao[cod] = {
                    field: str(origem.get(field) or "").strip()
                    for field in ("base_nome", "rm", "sc", "uf", "regional")
                }

        if _DATA_SOURCE == "reconstrucao":
            for cod, aprovado in _OVERRIDES_ORLEAN.items():
                existente = gestao.get(cod)
                if existente:
                    norm = lambda x: "".join(str(x or "").upper().split())
                    if norm(existente["base_nome"]) != norm(aprovado["base_nome"]):
                        raise RuntimeError(
                            f"Gestao {cod}: nome divergente da planilha conferida."
                        )
                    if "ORLEAN" not in str(existente["rm"]).upper():
                        raise RuntimeError(
                            f"Gestao {cod}: RM divergente da planilha conferida."
                        )
                gestao[cod] = dict(aprovado)

        if not gestao:
            raise RuntimeError(
                "A Gestao publicada nao retornou bases de Orlean; "
                "nao farei a consulta nacional completa."
            )
        codigos = sorted(gestao)
        _status["bases_excluidas_sc"] = bases_excluidas
        if bases_excluidas:
            print(f"[SEM MOV/RETIDOS] S/C Darley excluido: {bases_excluidas} base(s) fora dos indicadores.", flush=True)
        else:
            print("[SEM MOV/RETIDOS] AVISO: Darley nao encontrado na coluna S/C da Gestao publicada.", flush=True)

        # GROUP BY enxuto. Exclui motivos e nomes repetidos por remessa;
        # recupera os atributos oficiais pela Gestao de 146 bases.
        sql = f"""
            SELECT d.indicador,
                   d.data::text AS data,
                   COALESCE(d.base_codigo, '') AS base_codigo,
                   COALESCE(d.aging_valor, 0)::int AS aging_valor,
                   {_EXPRESSAO_PEDIDOS_RESUMO} AS pedidos,
                   COUNT(*)::bigint AS linhas
            FROM {_DETALHE_TABLE} AS d
            WHERE d.data >= %s::date
              AND d.base_codigo = ANY(%s::text[])
              AND d.indicador IN ('sem_mov', 'retidos')
              -- Filtra remessas "fantasmas" ANTES de agregar, afetando todos
              -- os indicadores, filtros de aging, rankings e downloads.
              {_SQL_EXCLUSAO}
            GROUP BY 1,2,3,4
            ORDER BY 2,1,3,4
        """
        resp = session.post(
            f"{_API_URL}/query", headers=_headers(),
            json={"sql": sql, "params": [inicio, codigos]},
            timeout=max(_TIMEOUT, 120),
        )
        if not resp.ok:
            raise RuntimeError(
                f"JT API /query resumo Orlean HTTP {resp.status_code}: "
                f"{resp.text[:500]}"
            )
        colunas_sql = (
            "indicador", "data", "base_codigo", "aging_valor", "pedidos", "linhas"
        )
        rows = _extrair_linhas(resp.json())

    if not rows:
        _status["fonte"] = f"PostgreSQL via JT API - somente Orlean ({_DATA_SOURCE})"
        _status["consulta_segundos"] = round(time.perf_counter() - inicio_perf, 2)
        _status["linhas_resumo"] = 0
        return pd.DataFrame(columns=COLUNAS)

    df = pd.DataFrame(
        rows if isinstance(rows[0], dict)
        else [dict(zip(colunas_sql, row)) for row in rows]
    )
    faltantes = set(colunas_sql) - set(df.columns)
    if faltantes:
        raise ValueError(f"JT API omitiu colunas de resumo: {sorted(faltantes)}")

    df["base_codigo"] = df["base_codigo"].fillna("").astype(str).str.strip()
    for field in ("base_nome", "uf", "rm", "sc", "regional"):
        df[field] = df["base_codigo"].map(
            {cod: dados[field] for cod, dados in gestao.items()}
        ).fillna("")
    df["indicador"] = df["indicador"].fillna("").astype(str).str.strip()
    df["data"] = df["data"].fillna("").astype(str).str.strip()
    for field in ("aging_valor", "pedidos", "linhas"):
        df[field] = pd.to_numeric(df[field], errors="coerce").fillna(0).astype("int64")
    df["aging_label"] = df["aging_valor"].astype(str) + " dias"
    df["acima_3"] = (df["aging_valor"] > 3).astype("int64")
    df["acima_10"] = (df["aging_valor"] > 10).astype("int64")
    df["motivo"] = ""

    _status["fonte"] = (
        f"PostgreSQL via JT API • somente bases de Orlean • {_DATA_SOURCE}"
    )
    _status["consulta_segundos"] = round(time.perf_counter() - inicio_perf, 2)
    _status["linhas_resumo"] = len(df)
    _status["bases_orlean"] = len(gestao)
    print(
        f"[SEM MOV/RETIDOS] Resumo Orlean: {len(df):,} linhas "
        f"de {len(gestao)} bases em {_status['consulta_segundos']}s; "
        f"cache {_CACHE_SECONDS}s.", flush=True
    )
    return df[COLUNAS].copy()

def consultar_contagem_remessas(
    indicador: str,
    inicio: str,
    fim: str,
    codigos: list[str],
    minimo_aging: int,
    maximo_aging: int | None,
) -> dict:
    """Conta remessas distintas no periodo E por dia, num unico SQL.

    A soma dos unicos diarios nao equivale ao unico do periodo.
    Os ids nao saem do banco; somente contagens sao enviadas ao painel.
    """
    if indicador not in ("sem_mov", "retidos"):
        raise ValueError("Indicador invalido para contagem de remessas.")
    if not codigos:
        return {"pacotes_unicos": 0, "acumulado": 0, "sem_remessa": 0,
                "evolucao": []}
    faixa_final = "AND d.aging_valor <= %s" if maximo_aging is not None else ""
    parametros = [inicio, fim, sorted(set(codigos)), indicador, minimo_aging]
    if maximo_aging is not None:
        parametros.append(maximo_aging)
    sql = f"""
        SELECT CASE WHEN GROUPING(d.data) = 1
                    THEN NULL ELSE d.data::text END AS data,
               COUNT(DISTINCT NULLIF(BTRIM(d.remessa), ''))
                   FILTER (WHERE {_CONDICAO_UNICO})::bigint
                   AS pacotes_unicos,
               COALESCE(SUM(d.pedidos), 0)::bigint AS acumulado,
               COUNT(*) FILTER (
                   WHERE {_CONDICAO_UNICO}
                     AND NULLIF(BTRIM(d.remessa), '') IS NULL
               )::bigint AS sem_remessa
        FROM {_DETALHE_TABLE} AS d
        WHERE d.data >= %s::date AND d.data <= %s::date
          AND d.base_codigo = ANY(%s::text[])
          AND d.indicador = %s
          AND d.aging_valor >= %s
          {faixa_final}
          {_SQL_EXCLUSAO}
        GROUP BY GROUPING SETS ((), (d.data))
        ORDER BY data NULLS FIRST
    """
    with requests.Session() as session:
        session.headers.update({"Accept-Encoding": "identity"})
        resp = session.post(
            f"{_API_URL}/query",
            headers=_headers(),
            json={"sql": sql, "params": parametros},
            timeout=max(_TIMEOUT, 120),
        )
    if not resp.ok:
        raise RuntimeError(
            f"JT API /query remessas unicas HTTP {resp.status_code}: "
            f"{resp.text[:250]}"
        )
    rows = _extrair_linhas(resp.json())
    if not rows:
        raise ValueError("Consulta de remessas distintas sem resultado.")
    total = None
    evolucao = []
    for row in rows:
        if isinstance(row, dict):
            valores = [row.get(k) for k in
                       ("data", "pacotes_unicos", "acumulado", "sem_remessa")]
        elif isinstance(row, (list, tuple)) and len(row) == 4:
            valores = list(row)
        else:
            raise ValueError("Formato invalido de contagem por dia.")
        dia, unicos, acumulado, sem_remessa = valores
        if any(v is None for v in (unicos, acumulado, sem_remessa)):
            raise ValueError("Contagem de remessas incompleta.")
        item = {
            "pacotes_unicos": int(unicos),
            "acumulado": int(acumulado),
            "sem_remessa": int(sem_remessa),
        }
        if dia is None:
            if total is not None:
                raise ValueError("Consulta repetiu o total consolidado.")
            total = item
        else:
            item["data"] = str(dia)[:10]
            evolucao.append(item)
    if total is None:
        raise ValueError("Consulta nao retornou total consolidado.")
    total["evolucao"] = sorted(evolucao, key=lambda item: item["data"])
    return total


def consultar_remessas_unicas_semanas(
    indicador: str,
    inicio_anterior: str,
    inicio_atual: str,
    fim_atual: str,
    codigos: list[str],
) -> dict:
    """Conta por remessa em cada semana para aging 4+ e 11+ numa consulta.

    Semanas sao DISTINCT independentes: a mesma remessa pode entrar nas
    duas semanas, mas nunca duas vezes dentro de uma mesma semana.
    """
    if indicador not in ("sem_mov", "retidos"):
        raise ValueError("Indicador invalido para comparacao semanal.")
    if not codigos:
        return {}
    sql = f"""
        WITH recorte AS (
            SELECT CASE WHEN d.data::date >= %s::date
                        THEN 'atual' ELSE 'anterior' END AS periodo,
                   NULLIF(BTRIM(d.remessa), '') AS remessa,
                   COALESCE(d.pedidos, 0) AS pedidos,
                   COALESCE(d.aging_valor, 0) AS aging
            FROM {_DETALHE_TABLE} AS d
            WHERE d.data >= %s::date AND d.data <= %s::date
              AND d.base_codigo = ANY(%s::text[])
              AND d.indicador = %s
              AND d.aging_valor > 3
              {_SQL_EXCLUSAO}
        )
        SELECT periodo,
               COUNT(DISTINCT remessa)
                   FILTER (WHERE aging > 3 AND {_CONDICAO_UNICO_SEMANA})::bigint AS unicos_4,
               COUNT(DISTINCT remessa)
                   FILTER (WHERE aging > 10 AND {_CONDICAO_UNICO_SEMANA})::bigint AS unicos_11,
               COALESCE(SUM(pedidos) FILTER (WHERE aging > 3), 0)::bigint
                   AS acumulado_4,
               COALESCE(SUM(pedidos) FILTER (WHERE aging > 10), 0)::bigint
                   AS acumulado_11,
               COUNT(*) FILTER (WHERE aging > 3 AND {_CONDICAO_UNICO_SEMANA}
                   AND remessa IS NULL)::bigint AS sem_remessa_4,
               COUNT(*) FILTER (WHERE aging > 10 AND {_CONDICAO_UNICO_SEMANA}
                   AND remessa IS NULL)::bigint AS sem_remessa_11
        FROM recorte
        GROUP BY periodo
    """
    with requests.Session() as session:
        session.headers.update({"Accept-Encoding": "identity"})
        resp = session.post(
            f"{_API_URL}/query",
            headers=_headers(),
            json={
                "sql": sql,
                "params": [inicio_atual, inicio_anterior, fim_atual,
                           sorted(set(codigos)), indicador],
            },
            timeout=max(_TIMEOUT, 120),
        )
    if not resp.ok:
        raise RuntimeError(
            f"JT API /query comparacao de unicos HTTP {resp.status_code}: "
            f"{resp.text[:250]}"
        )
    resultado = {}
    colunas = ("periodo", "unicos_4", "unicos_11", "acumulado_4",
               "acumulado_11", "sem_remessa_4", "sem_remessa_11")
    for row in _extrair_linhas(resp.json()):
        if isinstance(row, dict):
            campos = [row.get(k) for k in colunas]
        elif isinstance(row, (list, tuple)) and len(row) == len(colunas):
            campos = list(row)
        else:
            raise ValueError("Formato invalido da comparacao de remessas.")
        periodo, *valores = campos
        if periodo not in ("atual", "anterior") or any(
            v is None for v in valores
        ):
            raise ValueError("Comparacao de remessas sem periodo/contagens.")
        resultado[periodo] = dict(zip(colunas[1:], (int(v) for v in valores)))
    return resultado


def carregar() -> pd.DataFrame:
    """Carrega um snapshot agregado com cache curto para não repetir a query por endpoint."""
    global _cache_df, _cache_until
    agora = time.monotonic()
    if _cache_df is not None and agora < _cache_until:
        return _cache_df.copy()

    with _lock:
        agora = time.monotonic()
        if _cache_df is not None and agora < _cache_until:
            return _cache_df.copy()
        try:
            novo = _consultar_resumo()
            _cache_df = novo
            _cache_until = time.monotonic() + _CACHE_SECONDS
            _status["sincronizado_em"] = datetime.now(TIMEZONE).isoformat()
            _status["aviso"] = None
        except Exception as exc:
            if _cache_df is None:
                raise
            _cache_until = time.monotonic() + min(30, _CACHE_SECONDS)
            _status["aviso"] = (
                "Falha ao atualizar a JT API; mantendo o último snapshot válido. "
                f"{exc}"
            )
        return _cache_df.copy()



# Cache independente da volumetria, com invalidacao automatica.
_vol_lock = threading.Lock()
_vol_cache: pd.DataFrame | None = None
_vol_until = 0.0
_vol_warning = None


def carregar_volumetria() -> tuple[pd.DataFrame, str | None]:
    """Volumetria Outlet J+M por base/data publicada via JT API.

    So consulta a tabela pequena jt_outlet_volume_diario (nao baixa
    planilhas nem faz leitura completa de remessas). Quando a tabela
    ainda nao existir, indica indisponibilidade, jamais 0%.
    """
    global _vol_cache, _vol_until, _vol_warning
    agora = time.monotonic()
    if _vol_cache is not None and agora < _vol_until:
        return _vol_cache.copy(), _vol_warning

    with _vol_lock:
        if _vol_cache is not None and time.monotonic() < _vol_until:
            return _vol_cache.copy(), _vol_warning
        cols = ["data", "base_codigo", "coletada", "saida_entrega"]
        try:
            inicio = (
                datetime.now(TIMEZONE).date()
                - timedelta(days=_HISTORY_DAYS)
            ).isoformat()
            with requests.Session() as session:
                session.headers.update({"Accept-Encoding": "identity"})
                resp = session.post(
                    f"{_API_URL}/query",
                    headers=_headers(),
                    json={
                        "sql": f"""
                            SELECT data::text AS data, base_codigo,
                                   SUM(COALESCE(coletada::bigint,0))::bigint AS coletada,
                                   SUM(COALESCE(saida_entrega::bigint,0))::bigint AS saida_entrega
                            FROM {_VOLUME_TABLE}
                            WHERE data::date >= %s::date
                            GROUP BY data, base_codigo
                        """,
                        "params": [inicio],
                    },
                    timeout=_TIMEOUT,
                )
                if not resp.ok:
                    raise RuntimeError(
                        f"JT API tabela jt_outlet_volume_diario: "
                        f"HTTP {resp.status_code}: {resp.text[:250]}"
                    )
                rows = _extrair_linhas(resp.json())
                df = pd.DataFrame(
                    rows if rows and isinstance(rows[0], dict)
                    else [dict(zip(cols, row)) for row in rows],
                    columns=cols,
                )
                for campo in ("coletada", "saida_entrega"):
                    df[campo] = pd.to_numeric(
                        df[campo], errors="coerce"
                    ).fillna(0).astype("int64")
                df["data"] = df["data"].fillna("").astype(str).str.strip()
                df["base_codigo"] = df["base_codigo"].fillna("").astype(str).str.strip()

                # Gestao e a referencia para filtrar S/C e UF do Outlet.
                gresp = session.post(
                    f"{_API_URL}/query",
                    headers=_headers(),
                    json={
                        "sql": (
                            "SELECT base_codigo, rm, sc, uf "
                            "FROM public.jt_gestao_bases"
                        ),
                        "params": [],
                    },
                    timeout=_TIMEOUT,
                )
                if not gresp.ok:
                    raise RuntimeError(
                        f"JT API Gestao Outlet HTTP {gresp.status_code}: "
                        f"{gresp.text[:250]}"
                    )
                gc = ("base_codigo", "rm", "sc", "uf")
                g = pd.DataFrame(
                    (r if isinstance(r, dict) else dict(zip(gc, r)))
                    for r in _extrair_linhas(gresp.json())
                )
                if g.empty:
                    raise RuntimeError("Gestao publicada vazia")
                for campo in gc:
                    g[campo] = g[campo].fillna("").astype(str).str.strip()
                if _DATA_SOURCE == "reconstrucao":
                    for cod, aprovado in _OVERRIDES_ORLEAN.items():
                        existing = g[g["base_codigo"] == cod]
                        if not existing.empty:
                            if not existing["rm"].str.contains(
                                "ORLEAN", case=False, na=False
                            ).all():
                                raise RuntimeError(
                                    f"Gestao Outlet {cod}: RM conflitante."
                                )
                            g.loc[g["base_codigo"] == cod, ["rm", "sc", "uf"]] = [
                                aprovado["rm"], aprovado["sc"], aprovado["uf"]
                            ]
                        else:
                            g = pd.concat([g, pd.DataFrame([{
                                "base_codigo": cod, "rm": aprovado["rm"],
                                "sc": aprovado["sc"], "uf": aprovado["uf"],
                            }])], ignore_index=True)
                g = g[
                    g["rm"].str.contains("ORLEAN", case=False, na=False)
                    & ~g["sc"].map(sc_excluido)
                ]
                g = g.drop_duplicates(subset=["base_codigo"])
                df = df.merge(g[["base_codigo", "sc", "uf"]], on="base_codigo", how="inner")

            _vol_cache = df
            _vol_warning = None if not df.empty else (
                "Nenhuma volumetria Outlet publicada no periodo. "
                "Execute o importador dos tres arquivos atualizado."
            )
            _vol_until = time.monotonic() + (_CACHE_SECONDS if not df.empty else 60)
        except Exception as exc:
            _vol_cache = pd.DataFrame(
                columns=cols + ["sc", "uf"]
            )
            _vol_warning = (
                "Volumetria Outlet nao disponivel no PostgreSQL: "
                + str(exc)[:260]
            )
            _vol_until = time.monotonic() + 60
        return _vol_cache.copy(), _vol_warning

def status_fonte() -> dict:
    """Identifica a fonte e impede rotular reconstrucoes como oficiais."""
    resultado = {**_status, "modo_fonte": _DATA_SOURCE,
                 "tabela_numeradores": _DETALHE_TABLE,
                 "tabela_volume": _VOLUME_TABLE}
    if _DATA_SOURCE == "reconstrucao":
        resultado["homologacao"] = "pendente"
        resultado["aviso_homologacao"] = (
            "FONTE RECONSTRUIDA EM HOMOLOGACAO: Sem Mov calcula Aging por "
            "data do relatorio A menos ultima movimentacao M (conferir faixas O "
            "e exclusoes no JMS). Retidos calcula ATRASO desde entrega prevista "
            "N, e nao tempo real de RETENCAO da coluna X. Datas dos 10 XLSX "
            "Retidos ainda inferidas. Metas e taxas nao oficiais; cobertura "
            "Outlet pendente. Nao usar como KPI oficial ate homologar."
        )
        # Consulta a ultima data do cache JA carregado, sem consulta extra.
        # Cache nao inicializado = frescor desconhecido (nunca inventar data).
        if _cache_df is not None and not _cache_df.empty:
            datas = _cache_df["data"].dropna().astype(str)
            if not datas.empty:
                ultima = max(datas)
                resultado["ultima_data_snapshot"] = ultima
                try:
                    dias = (datetime.now(TIMEZONE).date()
                            - datetime.strptime(ultima[:10], "%Y-%m-%d").date()).days
                except ValueError:
                    dias = None
                if dias is not None and dias > 1:
                    resultado["aviso_atualizacao"] = (
                        f"ULTIMA CARGA: {ultima}. Fonte com {dias} dias "
                        "desde o ultimo snapshot; nao representa dados atuais."
                    )
    return resultado
