-- J&T | reconstrucao independente Sem Mov e Retidos | 2026-12-03
-- O banco legado public.* e as tabelas do Outlet NAO sao tocados.
-- Execute via importar_reconstrucao.py --aplicar; nunca via PowerShell puro.
CREATE SCHEMA IF NOT EXISTS jt_reconstrucao;
CREATE TABLE IF NOT EXISTS jt_reconstrucao.sem_mov ();
CREATE TABLE IF NOT EXISTS jt_reconstrucao.retidos ();

ALTER TABLE jt_reconstrucao.sem_mov
 ADD COLUMN IF NOT EXISTS data DATE,
 ADD COLUMN IF NOT EXISTS remessa TEXT,
 ADD COLUMN IF NOT EXISTS base_codigo TEXT,
 ADD COLUMN IF NOT EXISTS base_nome TEXT,
 ADD COLUMN IF NOT EXISTS unidade_responsavel TEXT,
 ADD COLUMN IF NOT EXISTS ultima_operacao TEXT,
 ADD COLUMN IF NOT EXISTS ultima_movimentacao DATE,
 ADD COLUMN IF NOT EXISTS aging_dias INTEGER,
 ADD COLUMN IF NOT EXISTS aging_origem TEXT,
 ADD COLUMN IF NOT EXISTS arquivo_origem TEXT,
 ADD COLUMN IF NOT EXISTS aba_origem TEXT,
 ADD COLUMN IF NOT EXISTS linha_origem INTEGER,
 ADD COLUMN IF NOT EXISTS dados_originais JSONB;

ALTER TABLE jt_reconstrucao.retidos
 ADD COLUMN IF NOT EXISTS data DATE,
 ADD COLUMN IF NOT EXISTS remessa TEXT,
 ADD COLUMN IF NOT EXISTS base_codigo TEXT,
 ADD COLUMN IF NOT EXISTS base_nome TEXT,
 ADD COLUMN IF NOT EXISTS prevista_entrega DATE,
 ADD COLUMN IF NOT EXISTS atraso_dias INTEGER,
 ADD COLUMN IF NOT EXISTS motivo_nivel_1 TEXT,
 ADD COLUMN IF NOT EXISTS motivo_nivel_2 TEXT,
 ADD COLUMN IF NOT EXISTS arquivo_origem TEXT,
 ADD COLUMN IF NOT EXISTS aba_origem TEXT,
 ADD COLUMN IF NOT EXISTS linha_origem INTEGER,
 ADD COLUMN IF NOT EXISTS dados_originais JSONB;

CREATE UNIQUE INDEX IF NOT EXISTS ux_jtr_sem_mov_data_remessa
 ON jt_reconstrucao.sem_mov (data, remessa);
CREATE UNIQUE INDEX IF NOT EXISTS ux_jtr_retidos_data_remessa
 ON jt_reconstrucao.retidos (data, remessa);

CREATE INDEX IF NOT EXISTS ix_jtr_sem_mov_data_base_aging
 ON jt_reconstrucao.sem_mov (data, base_codigo, aging_dias);
CREATE INDEX IF NOT EXISTS ix_jtr_retidos_data_base_aging
 ON jt_reconstrucao.retidos (data, base_codigo, atraso_dias);
CREATE INDEX IF NOT EXISTS ix_jtr_sem_mov_unidade
 ON jt_reconstrucao.sem_mov (unidade_responsavel);
CREATE INDEX IF NOT EXISTS ix_jtr_sem_mov_arquivo
 ON jt_reconstrucao.sem_mov (arquivo_origem);
CREATE INDEX IF NOT EXISTS ix_jtr_retidos_arquivo
 ON jt_reconstrucao.retidos (arquivo_origem);

CREATE TABLE IF NOT EXISTS jt_reconstrucao.cargas (
 indicador TEXT NOT NULL CHECK (indicador IN ('sem_mov','retidos')),
 arquivo TEXT NOT NULL,
 tamanho_bytes BIGINT NOT NULL,
 modificado_ns BIGINT NOT NULL,
 linhas_lidas BIGINT NOT NULL,
 linhas_importadas BIGINT NOT NULL,
 sem_aging BIGINT NOT NULL DEFAULT 0,
 importado_em TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY (indicador, arquivo)
);

COMMENT ON TABLE jt_reconstrucao.sem_mov IS
 'Dados novos: A=data, B=remessa, K=ultima operacao, M=ultima movimentacao, N=proxima parada, O=aging categorico JMS, U=unidade; aging exato por A-M e raw JSONB por remessa';
COMMENT ON TABLE jt_reconstrucao.retidos IS
 'Dados novos: A=remessa, C/D=base, N=previsao, U/V=problemas; snapshot confirmado externamente';
COMMENT ON TABLE jt_reconstrucao.cargas IS
 'Controle incremental: ignora arquivo ja importado; bloqueia modificacao do mesmo nome sem revisao';
