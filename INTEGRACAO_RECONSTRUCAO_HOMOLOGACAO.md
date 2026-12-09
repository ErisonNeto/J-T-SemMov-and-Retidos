# Integracao da reconstrucao Sem Mov + Retidos + Outlet (07/12/2026)

## Objetivo
Utilizar as novas tabelas ja importadas na VM da J&T:
- \`jt_reconstrucao.sem_mov\`: 4.447.710 remessas-dia (23/11 a 02/12/26).
- \`jt_reconstrucao.retidos\`: 319.412 remessas-dia (datas inferidas).
- \`jt_reconstrucao.volume_diario\`: 4.227 bases-dia Outlet, denominador J+M.

**NAO e atualizacao oficial ainda.** O modo de producao continua \`JT_DATA_SOURCE=legado\`.
Nao mude esta variavel ate a conferencia dos pontos abaixo.

## Correcao dos calculos
- Sem Mov: \`aging = data (coluna A) - ultima_movimentacao (coluna M)\`. N nao entra nesse calculo.
- Retidos: \`atraso_dias = max(0, data_snapshot - data_prevista (coluna N))\`.
- Peso de cada remessa: coluna **C (Pedidos)** para Sem Mov, coluna **B (Pedidos)** para Retidos, guardadas em \`dados_originais\` JSONB. **Nao usar 1 por linha** para percentuais; preservar duas medidas:
  - pacotes unicos = \`COUNT(DISTINCT remessa)\`;
  - acumulado de pedidos = \`SUM(pedidos)\`.
- Denominador: \`SUM(Outlet.coletada + Outlet.saida_entrega)\` da mesma base/data.
- Excluir Avaria, Extravio e PNR somente com status finalizado/encerrado, respeitando data de fechamento; nao excluir apelacoes/estornos.
- Exclusao de Middle Mile / Darley pela Gestao publicada.
- Sem Mov com unidade sem Gestao validada permanece fora da regional, e nao entra automaticamente por se encontrar no Outlet.

## Gestao validada com planilha GP-PA (8)
- F LRJ-AP 961273 -> Alana Oliveira do Nascimento (ativa), AP;
- F CPP-PA 961640 -> Ana Beatriz Soares da Cunha (Aguardando Inicio), PA;
- F TCM-PA 961621 -> Fernando Silva Oliveira (ativa), PA.
- LRJ-AP 961446 e base antiga distinta de F LRJ-AP 961273.
- F NPG-PA 961642 NAO foi encontrada na Gestao GP-PA (8) e nao recebe RM/S/C por inferencia.
- Divergencias 893107 e 961465 nao devem receber atribuicao por nome sem verificacao.

## Implementacao proposta neste branch
- \`sql/painel_reconstrucao_v1.sql\` cria **materialized view isolada** \`jt_reconstrucao.painel_detalhe_v1\` para Orlean, com normalizacao nao ambigua e arbitragens finais excluidas.
- \`preparar_fonte_painel.py\` faz validacao em modo SELECT; com \`--aplicar\` preenche a view, cria indices e confere remessas, pesos e dias, ou da ROLLBACK.
- \`arquivos.py\`: mesmo API existente; modo \`legado\` (default) e \`reconstrucao\` (opt-in); resumo, unicos, evolucao e Outlet usam a MESMA fonte. O Render NAO acessa a VM 192.168.56.10 diretamente: acessa a JT API existente.
- \`tests/test_fonte_reconstruida.py\`: testes com respostas da JT API simuladas, sem banco real.
- O codigo deste branch NAO e deployado automaticamente no Render (servico aponta para main).

## Procedimento de homologacao na VM
No clone do repo, checkout deste branch para copiar os arquivos sem mexer no repo de producao:
\`\`\`powershell
$repo = "C:\Users\J&T Cliente\Documents\Dashboard\SEM MOV - RETIDO - ATUALIZADO"
$destino = "C:\Users\J&T Cliente\Documents\Dashboard\SEM MOV - RETIDO"
cd $repo
git fetch origin
git switch feat/integracao-reconstrucao-dez2026
git pull --ff-only origin feat/integracao-reconstrucao-dez2026

Copy-Item ".\preparar_fonte_painel.py" $destino -Force
New-Item -ItemType Directory "$destino\sql" -Force | Out-Null
Copy-Item ".\sql\painel_reconstrucao_v1.sql" "$destino\sql\" -Force
cd $destino

.\.venv\Scripts\python.exe .\preparar_fonte_painel.py
\`\`\`
Apenas apos os totais de fontes conferirem, preparar a tabela isolada:
\`\`\`powershell
.\.venv\Scripts\python.exe .\preparar_fonte_painel.py --aplicar
\`\`\`
Isso NAO atualiza \`public.*\` e NAO troca o Render.

## Gates obrigatorios ANTES de mudar Render
1. **Datas reais de Retidos**: confirmar no JMS as datas de referencia de TODOS os 10 XLSX e registrar o comprovante. A ordem dos nomes de exportacao nao prova a data de consulta.
2. **Bases pendentes**: conferir F NPG-PA e outras sem Gestao; manter codigos nao confirmados fora do indicador, com lista de exclusoes documentada. A unidade F CPP-PA aguarda inicio e sua situacao operacional exige verificacao.
3. **Pesos e arbitragens**: comparar sum(Pedidos) e count(remessas) dia/base com os dados JMS, inclusive a exclusao do fechamento; verificar datas de encerramento.
4. **Permissao JT API**: a credencial do \`JT_API_URL\` usada no Render deve poder executar SELECT em \`jt_reconstrucao.painel_detalhe_v1\` e \`jt_reconstrucao.volume_diario\`; nao presumir que o usuario da API e o mesmo \`jt_app\`.
5. **Cobertura e atualizacao**: a base atual so inclui 23/11-02/12; nao apresentar dados 07/12 como se fossem atuais. Configurar cargas futuras antes de chamar "tempo real".
6. **Testes**: rodar unittest e testar endpoints \`/api/filters\`, \`/api/dashboard\`, \`/api/pacotes-unicos\`, \`/api/comparacao-pacotes-unicos\`; revisar percentual por periodo e S/C.

Somente depois dos gates atendidos: fazer merge PR em main e colocar
\`JT_DATA_SOURCE=reconstrucao\` no servico Render. As mesmas configs permitem
rollback imediato para \`JT_DATA_SOURCE=legado\`.

**Nao fazer deploy manual de um commit de auditoria esperando que ele mude os dados.**

## Ativacao provisoria sem Outlet (09/12/2026)

O painel pode ser ativado com a fonte reconstruida antes do novo envio do Outlet para liberar consulta de acumulado, Aging, remessas unicas, variacao, rankings, filtros e snapshots disponiveis.

- As taxas que dependem de Outlet ficam indisponiveis quando houver base-dia sem denominador correspondente; o painel informa as lacunas. Nao estimar nem substituir denominador ausente por zero.
- As datas de Retidos continuam inferidas pela ordem de exportacao e pendentes de confirmacao no JMS. A tela deve identifica-las como homologacao.
- A cobertura disponivel nesta carga termina em 02/12/2026. Nao tratar como dados atuais ou como KPI oficial.

A ativacao provisoria nao dispensa a homologacao das datas de Retidos, a revisao das bases pendentes e a carga do Outlet para publicar percentuais oficiais.
