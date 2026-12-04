-- Outlet para percentuais do NOVO Sem Mov / Retidos.
-- NAO altera public.*, nao substitui volume ja usado pelo Render.
-- Chave da volumetria: (data, base_codigo).
CREATE SCHEMA IF NOT EXISTS jt_reconstrucao;

CREATE TABLE IF NOT EXISTS jt_reconstrucao.volume_diario (
    data DATE NOT NULL,
    base_codigo TEXT NOT NULL,
    base_nome TEXT,
    franqueado TEXT,
    uf TEXT,
    cidade TEXT,
    coletada BIGINT NOT NULL CHECK (coletada >= 0),
    expedida BIGINT NOT NULL CHECK (expedida >= 0),
    recebida BIGINT NOT NULL CHECK (recebida >= 0),
    saida_entrega BIGINT NOT NULL CHECK (saida_entrega >= 0),
    entregue_assinatura BIGINT NOT NULL CHECK (entregue_assinatura >= 0),
    arquivo_origem TEXT NOT NULL,
    importado_em TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (data, base_codigo)
);

CREATE INDEX IF NOT EXISTS ix_jtr_vol_base_data
    ON jt_reconstrucao.volume_diario (base_codigo, data);
CREATE INDEX IF NOT EXISTS ix_jtr_vol_franqueado_data
    ON jt_reconstrucao.volume_diario (franqueado, data);

CREATE TABLE IF NOT EXISTS jt_reconstrucao.cargas_outlet (
    sha256 TEXT PRIMARY KEY,
    arquivo TEXT NOT NULL,
    bytes BIGINT NOT NULL,
    linhas INTEGER NOT NULL,
    importado_em TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE jt_reconstrucao.volume_diario IS
'Denominador Outlet por dia/base: coletada J + saida para entrega M; dados de todas as regionais.';

-- Observacao: os numeradores de jt_reconstrucao ainda nao foram
-- conciliados com as bases da Gestao Orlean ou arbitragem finalizada.
-- Por isso esta view e apenas PREVIA/DIAGNOSTICO, NAO KPI publicado.
CREATE OR REPLACE VIEW jt_reconstrucao.previa_percentuais_volume AS
WITH sm AS (
    SELECT data, base_codigo,
           COUNT(*)::bigint AS remessas_snapshot,
           COUNT(*) FILTER (WHERE ultima_movimentacao IS NULL)::bigint AS sem_data_m,
           COUNT(*) FILTER (WHERE ultima_movimentacao IS NOT NULL
              AND (data - ultima_movimentacao) > 3)::bigint AS remessas_4_mais
      FROM jt_reconstrucao.sem_mov
     WHERE base_codigo IS NOT NULL AND base_codigo <> ''
     GROUP BY data, base_codigo
),
rt AS (
    SELECT data, base_codigo,
           COUNT(*)::bigint AS remessas_snapshot,
           COUNT(*) FILTER (WHERE atraso_dias > 3)::bigint AS remessas_4_mais
      FROM jt_reconstrucao.retidos
     WHERE base_codigo IS NOT NULL AND base_codigo <> ''
     GROUP BY data, base_codigo
)
SELECT v.data, v.base_codigo, v.base_nome, v.franqueado, v.uf,
       v.coletada, v.saida_entrega,
       (v.coletada + v.saida_entrega)::bigint AS volume_operacional,
       sm.remessas_snapshot AS sem_mov_total,
       sm.remessas_4_mais AS sem_mov_4_mais,
       CASE
           WHEN sm.remessas_snapshot IS NOT NULL
                AND sm.sem_data_m = 0
                AND (v.coletada + v.saida_entrega) > 0
           THEN ROUND(100.0 * sm.remessas_4_mais /
                      (v.coletada + v.saida_entrega), 4)
           ELSE NULL
       END AS percentual_sem_mov_previa,
       rt.remessas_snapshot AS retidos_total,
       rt.remessas_4_mais AS retidos_4_mais,
       CASE
           WHEN rt.remessas_snapshot IS NOT NULL
                AND (v.coletada + v.saida_entrega) > 0
           THEN ROUND(100.0 * rt.remessas_4_mais /
                      (v.coletada + v.saida_entrega), 4)
           ELSE NULL
       END AS percentual_retidos_previa
  FROM jt_reconstrucao.volume_diario AS v
  LEFT JOIN sm ON sm.data = v.data AND sm.base_codigo = v.base_codigo
  LEFT JOIN rt ON rt.data = v.data AND rt.base_codigo = v.base_codigo;

COMMENT ON VIEW jt_reconstrucao.previa_percentuais_volume IS
'APENAS DIAGNOSTICO: conferir vinculo U -> Gestao Orlean e exclusoes Avaria/Extravio/PNR antes de usar no painel.';
