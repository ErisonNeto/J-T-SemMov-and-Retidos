-- J&T | Fonte de painel reconstruida. Versao experimental, NAO publica.
-- Materializa SOMENTE bases atualmente vinculadas ao RM Orlean na Gestao.
-- Remessas sem correspondencia exata / univoca ficam FORA, sem palpite
-- de responsavel a partir do Outlet.
-- Sem Mov: aging numerico calculado por A - M; Retidos: atraso da data prevista.
-- Avaria / Extravio / PNR finalizados so sao excluidos a partir do
-- encerramento (ou sempre, quando a data de encerramento nao esta preenchida).
-- Nunca toca tabelas public.*, nem as 3 fontes brutas jt_reconstrucao.

CREATE SCHEMA IF NOT EXISTS jt_reconstrucao;

CREATE MATERIALIZED VIEW IF NOT EXISTS jt_reconstrucao.painel_detalhe_v1 AS
WITH gestao_origem AS (
    SELECT base_codigo::text, base_nome::text, rm::text, sc::text, uf::text
    FROM public.jt_gestao_bases
    UNION ALL
    -- Fontes: planilha "Gestao de colaboradores_Responsaveis atuais_GP-PA(8).xlsx".
    -- F LRJ-AP ativa, da Alana. NAO e LRJ-AP (961446), desativada.
    SELECT '961273', 'F LRJ-AP', 'ORLEAN DA SILVA DO NASCIMENTO',
           'ALANA OLIVEIRA DO NASCIMENTO', 'AP'
    WHERE NOT EXISTS (
        SELECT 1 FROM public.jt_gestao_bases
        WHERE BTRIM(base_codigo::text) = '961273'
    )
    UNION ALL
    -- F CPP-PA tem gestor confirmado, mas status "Aguardando Inicio";
    -- manter essa observacao na homologacao.
    SELECT '961640', 'F CPP-PA', 'ORLEAN DA SILVA DO NASCIMENTO',
           'ANA BEATRIZ SOARES DA CUNHA', 'PA'
    WHERE NOT EXISTS (
        SELECT 1 FROM public.jt_gestao_bases
        WHERE BTRIM(base_codigo::text) = '961640'
    )
), g_agrupada AS (
    SELECT BTRIM(base_codigo::text) AS base_codigo,
           MIN(base_nome::text) AS base_nome,
           MIN(rm::text) AS rm,
           MIN(sc::text) AS sc,
           MIN(uf::text) AS uf
    FROM gestao_origem
    WHERE NULLIF(BTRIM(base_codigo::text), '') IS NOT NULL
    GROUP BY BTRIM(base_codigo::text)
    -- Sem escolher arbitrariamente o responsavel quando houver conflito.
    HAVING COUNT(DISTINCT (
        COALESCE(base_nome::text, ''),
        COALESCE(rm::text, ''),
        COALESCE(sc::text, ''),
        COALESCE(uf::text, '')
    )) = 1
), nome_unico AS (
    SELECT REGEXP_REPLACE(UPPER(BTRIM(base_nome)),
                          '[[:space:]]+', ' ', 'g') AS nome_canonico,
           MIN(base_codigo) AS base_codigo
    FROM g_agrupada
    WHERE NULLIF(BTRIM(base_nome), '') IS NOT NULL
    GROUP BY 1
    HAVING COUNT(DISTINCT base_codigo) = 1
), candidatos_sem_mov AS (
    SELECT s.data, s.remessa, s.ultima_movimentacao, s.arquivo_origem,
           BTRIM(s.dados_originais->>'C') AS pedidos_txt,
           COALESCE(c.base_codigo, n.base_codigo) AS base_codigo
    FROM jt_reconstrucao.sem_mov AS s
    LEFT JOIN g_agrupada AS c
      ON c.base_codigo = NULLIF(BTRIM(s.base_codigo), '')
    LEFT JOIN nome_unico AS n
      ON NULLIF(BTRIM(s.base_codigo), '') IS NULL
     AND n.nome_canonico = REGEXP_REPLACE(
           UPPER(BTRIM(s.unidade_responsavel)), '[[:space:]]+', ' ', 'g'
         )
), fonte AS (
    SELECT 'sem_mov'::text AS indicador, s.data, s.remessa,
           s.base_codigo,
           (s.data - s.ultima_movimentacao)::integer AS aging_valor,
           s.arquivo_origem, s.pedidos_txt
    FROM candidatos_sem_mov AS s
    JOIN g_agrupada AS g ON g.base_codigo = s.base_codigo
    WHERE UPPER(g.rm) LIKE '%ORLEAN%'
      AND UPPER(g.sc) NOT LIKE '%DARLEY WALLACE CUNHA QUARESMA%'
      AND UPPER(BTRIM(g.sc)) <> 'DARLEY'
      AND s.ultima_movimentacao IS NOT NULL

    UNION ALL

    SELECT 'retidos'::text, r.data, r.remessa,
           g.base_codigo,
           r.atraso_dias::integer AS aging_valor,
           r.arquivo_origem, BTRIM(r.dados_originais->>'B') AS pedidos_txt
    FROM jt_reconstrucao.retidos AS r
    JOIN g_agrupada AS g
      ON g.base_codigo = BTRIM(r.base_codigo)
    WHERE UPPER(g.rm) LIKE '%ORLEAN%'
      AND UPPER(g.sc) NOT LIKE '%DARLEY WALLACE CUNHA QUARESMA%'
      AND UPPER(BTRIM(g.sc)) <> 'DARLEY'
      AND r.atraso_dias IS NOT NULL
)
SELECT f.indicador, f.data, f.base_codigo, f.remessa,
       f.aging_valor,
       -- Pedidos nao e sempre 1 por remessa: Sem Mov C, Retidos B.
       -- Falha fechada para textos invalidos, auditados apos o refresh.
       CASE
           WHEN f.pedidos_txt ~ '^[0-9]+([.,]0+)?
FROM fonte AS f
WHERE NULLIF(BTRIM(f.remessa), '') IS NOT NULL
  AND NOT EXISTS (
      SELECT 1 FROM public.jt_arbitragem_ocorrencias AS a
      WHERE BTRIM(a.remessa) = BTRIM(f.remessa)
        AND NULLIF(BTRIM(a.remessa), '') IS NOT NULL
        AND a.tipo IN ('Avaria', 'Extravio', 'PNR')
        AND UPPER(BTRIM(COALESCE(a.status, ''))) IN
              ('PROCESSO ENCERRADO', 'ARBITRAGEM FINALIZADA')
        AND (
            NULLIF(BTRIM(a.fechada_em::text), '') IS NULL
            OR (
                LEFT(BTRIM(a.fechada_em::text), 10)
                   ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
                AND LEFT(BTRIM(a.fechada_em::text), 10)::date <= f.data
            )
            OR LEFT(BTRIM(a.fechada_em::text), 10)
               !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
        )
  )
WITH NO DATA;

-- Indices sao criados apos o primeiro REFRESH pelo script Python.
-- A view NAO sera consumida no Render ate JT_DATA_SOURCE=reconstrucao.

           THEN SPLIT_PART(REPLACE(f.pedidos_txt, ',', '.'), '.', 1)::bigint
           ELSE NULL
       END AS pedidos,
       1::bigint AS linhas,
       f.arquivo_origem
FROM fonte AS f
WHERE NULLIF(BTRIM(f.remessa), '') IS NOT NULL
  AND NOT EXISTS (
      SELECT 1 FROM public.jt_arbitragem_ocorrencias AS a
      WHERE BTRIM(a.remessa) = BTRIM(f.remessa)
        AND NULLIF(BTRIM(a.remessa), '') IS NOT NULL
        AND a.tipo IN ('Avaria', 'Extravio', 'PNR')
        AND UPPER(BTRIM(COALESCE(a.status, ''))) IN
              ('PROCESSO ENCERRADO', 'ARBITRAGEM FINALIZADA')
        AND (
            NULLIF(BTRIM(a.fechada_em::text), '') IS NULL
            OR (
                LEFT(BTRIM(a.fechada_em::text), 10)
                   ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
                AND LEFT(BTRIM(a.fechada_em::text), 10)::date <= f.data
            )
            OR LEFT(BTRIM(a.fechada_em::text), 10)
               !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
        )
  )
WITH NO DATA;

-- Indices sao criados apos o primeiro REFRESH pelo script Python.
-- A view NAO sera consumida no Render ate JT_DATA_SOURCE=reconstrucao.
