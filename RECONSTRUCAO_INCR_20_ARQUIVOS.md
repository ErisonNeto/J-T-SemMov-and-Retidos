# Reconstrucao independente — Sem Mov e Retidos (03/12/2026)

## Estado real

- Historico public.sem_mov_retidos_detalhe: NAO TOCADO.
- Outlet: NAO TOCADO.
- Tabelas novas: jt_reconstrucao.sem_mov e jt_reconstrucao.retidos.
- Script sql/estrutura_reconstrucao_v1.sql adiciona colunas e indices SOMENTE nas tabelas novas e cria jt_reconstrucao.cargas.
- Script importar_reconstrucao.py importa as fontes sem executar novamente a auditoria.
- O SQLite unicos_auditoria.sqlite guarda apenas remessas distintas, nao contem todos os campos de cada linha. **Uma leitura de IMPORTACAO de cada um dos 20 XLSX ainda e necessaria**.
- Execucoes seguintes ignoram arquivos ja importados sem alteracao; mudancas de um arquivo bloqueiam automaticamente a reimportacao.

## Estrutura local

    SEM MOV - RETIDO/
      dados/
        sem_mov/           (10 relatorios XLSX originais)
        retidos/           (10 relatorios XLSX originais)
        auditoria_do_zero/cabecalhos_e_auditoria.json
      sql/estrutura_reconstrucao_v1.sql
      auditar_fontes_novas.py
      importar_reconstrucao.py

ZIPs sao inteiramente ignorados.

## Passo 1 - atualizar arquivos do GitHub

No PowerShell:

    $repo = "C:\Users\J&T Cliente\Documents\Dashboard\SEM MOV - RETIDO - ATUALIZADO"
    $exec = "C:\Users\J&T Cliente\Documents\Dashboard\SEM MOV - RETIDO"
    cd $repo
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw "Falha no git pull" }
    Copy-Item ".\importar_reconstrucao.py" $exec -Force
    New-Item -ItemType Directory "$exec\sql" -Force | Out-Null
    Copy-Item ".\sql\estrutura_reconstrucao_v1.sql" "$exec\sql\" -Force
    cd $exec

## Passo 2 - planejamento RAPIDO, nao reabre XLSX

    .\.venv\Scripts\python.exe .\importar_reconstrucao.py --entrada ".\dados" --inicio-retidos 2026-11-23

Seleciona apenas 10 Sem Mov e 10 Retidos. Se o JSON da auditoria anterior
estiver disponivel, recupera a contagem esperada de cada arquivo SEM REABRIR Excel.

IMPORTANTE: Retidos nao informa necessariamente a data operacional no nome.
O script PROPOE associar os 10 XLSX em ordem cronologica do nome a
23/11, 24/11, ..., 02/12. Essa associacao exige conferencia no JMS.
O nome 20261203 indica exportacao, nao data do snapshot.
Sem Mov usa a coluna A de CADA LINHA; pode haver datas diferentes na mesma aba.

## Passo 3 - testes locais (sem acessar banco)

    .\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_importar_reconstrucao.py" -v

## Passo 4 - importacao (SOMENTE com datas Retidos confirmadas no JMS)

O arquivo `dados/auditoria_do_zero/homologacao_datas_retidos.csv` precisa ter
`data_real_confirmada_no_jms` e `evidencia_jms` preenchidas em cada um dos
10 arquivos, com evidencias da selecao/data do relatorio no JMS.
Data de exportacao 03/12 NAO prova a data do snapshot.

    .\.venv\Scripts\python.exe .\importar_reconstrucao.py --entrada ".\dados" --inicio-retidos 2026-11-23 --aplicar --manifesto-datas-retidos ".\dados\auditoria_do_zero\homologacao_datas_retidos.csv"

A opcao antiga `--confirmar-ordem-retidos` NAO autoriza uma carga nova.
Quando uma data confirmada divergir do historico ja salvo, o importador
interrompe a operacao: e necessaria recarga controlada e validação, nunca
sobrescrita silenciosa. Os 10 arquivos antigos ainda NAO foram homologados.

Pede senha PostgreSQL local (nao compartilhe). Uma transacao por arquivo.
Em falha, faz rollback do XLSX atual, mantendo os anteriores.
Preserva as colunas operacionais e todos os valores de origem nao vazios
em dados_originais JSONB, para auditoria posterior.

### Sem Mov

- Data A; remessa B (C nao e volume).
- Ultima operacao K, data ultima movimentacao M.
- No XLSX ORIGINAL do JMS, N = Proxima parada e O = Aging categorico.
- Aging exato da reconstrucao: data A menos data da ultima operacao M.
- NUNCA usar N como aging. O permanece no JSONB para conferencia.
- Unidade responsavel U (NUNCA I/J).
- Codigo de base somente quando explicitamente presente em U.
- O vinculo de gestor/S-C sera reconciliado depois com a Gestao Orlean.

### Retidos

- Remessa A (B nao e volume).
- Base C/D, data prevista N, motivo primeiro nivel U e segundo nivel V.
- Atraso = max(0, snapshot confirmado - N). Nao usa coluna X.

### Volume, snapshots e deduplicacao

- Chave diaria por indicador: data + numero de remessa.
- Repete a remessa em DIAS diferentes se ainda estiver pendente.
- Pacotes unicos do periodo: COUNT(DISTINCT remessa).
- Pedidos acumulados: COUNT(*) dos snapshots diarios, com filtros por aging.
- As contagens da auditoria anterior (2.633.164 Sem Mov e 177.987 Retidos)
  sao distinct globais e nao a quantidade de snapshots a inserir.
- A selecao nacional nao equivale ao recorte de RM Orlean.
- Gestao Orlean, filtros de arbitragem e dashboard atual permanecem inalterados.

### Seguranca, espaco e recuperacao

- Nenhum DELETE/DROP em tabelas legadas, nenhum deploy Render automatico.
- JSONB de remessas, staging e indexes podem ocupar varios GB na VM.
  Verifique espaco livre no volume PostgreSQL antes de importar.
- Falhas no arquivo atual acionam rollback; dados de outros arquivos preservados.
- Arquivo de mesmo nome e metadados inalterados: SKIP sem ler XLSX.
- Arquivo de mesmo nome alterado: bloqueio, sem sobrescrever por engano.
- Falha de contagem contra auditoria anterior: rollback.
- Mais de 1% sem data M valida para calcular aging Sem Mov: rollback.
- Data prevista N invalida em Retidos: rollback.

## Verificar cargas

    SELECT indicador, COUNT(*), SUM(linhas_lidas), SUM(linhas_importadas)
    FROM jt_reconstrucao.cargas GROUP BY indicador;


## Revisao de integridade das REMESSAS (sem Outlet)

A branch de homologacao inclui `verificar_integridade_remessas.py`, que faz
SOMENTE SELECT e imprime diretamente no terminal:

- Sem Mov: soma de remessas-dia, remessas unicas por periodo, Aging A-M,
  ausencia de M e registros cuja ultima operacao contem expedicao.
- Retidos: remessas-dia, remessas unicas, atraso baseado em N, integridade
  do calculo e datas ainda inferidas dos 10 XLSX.
- As duas fontes: contagem de pacotes distinta de soma do campo Pedidos
  JMS (Sem Mov C, Retidos B); duplicidade de remessa/data; cortes 4+ e 11+.

    .\.venv\Scripts\python.exe .\verificar_integridade_remessas.py

Importacoes futuras rejeitam remessas repetidas no mesmo dia com
informacoes operacionais divergentes, mesmo quando antes o Excel permitiria
escolher a ultima linha. Nao altera cargas que ja estao no banco.

Nota: A conciliacao com o "Historico > Resumo da qualidade" do JMS e a
definicao do corte Retidos (3+ mencionado pelo Rafael vs. 4+ no painel)
ainda precisam de evidencia operacional. Nao atribuir status OFICIAL ao
indicador antes dessas comparacoes.
