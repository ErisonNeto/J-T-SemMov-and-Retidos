-- Reinicio controlado de Sem Mov e Retidos
-- 2026-12-03
-- Cria duas estruturas NOVAS e VAZIAS para modelar do zero.
-- Sem herdar colunas, chaves, regras de aging ou importacao legadas.
--
-- IMPORTANTE:
-- 1. O dashboard atual ainda le public.sem_mov_retidos_detalhe.
-- 2. Nao destrua a tabela legada ate o novo backend estar pronto.
-- 3. Este script NAO apaga dados e nao muda o dashboard online.
--
-- PostgreSQL aceita tabelas sem colunas. Em etapas seguintes,
-- adicionaremos SOMENTE as colunas escolhidas pelo usuario.

BEGIN;

CREATE SCHEMA IF NOT EXISTS jt_reconstrucao;

CREATE TABLE IF NOT EXISTS jt_reconstrucao.sem_mov (
);

CREATE TABLE IF NOT EXISTS jt_reconstrucao.retidos (
);

COMMENT ON TABLE jt_reconstrucao.sem_mov IS
    'Sem Mov: estrutura zerada para reconstrucao; NAO usar mapeamento legado.';

COMMENT ON TABLE jt_reconstrucao.retidos IS
    'Retidos: estrutura zerada para reconstrucao; NAO usar mapeamento legado.';

COMMIT;

-- Verificacao (nao destrutiva):
SELECT n.nspname AS esquema,
       c.relname AS tabela,
       COUNT(a.attname) AS quantidade_colunas
FROM pg_class AS c
JOIN pg_namespace AS n ON n.oid = c.relnamespace
LEFT JOIN pg_attribute AS a
  ON a.attrelid = c.oid
 AND a.attnum > 0 AND NOT a.attisdropped
WHERE n.nspname = 'jt_reconstrucao'
  AND c.relname IN ('sem_mov', 'retidos')
  AND c.relkind = 'r'
GROUP BY n.nspname, c.relname
ORDER BY c.relname;
