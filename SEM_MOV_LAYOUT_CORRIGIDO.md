# Sem Movimentacao — criterio corrigido (2026-12-03)

## Origem JMS e banco

| Coluna | Uso |
| --- | --- |
| A | Data do relatorio e snapshot |
| B | Numero da remessa; uma contagem por numero distinto no mesmo dia |
| C | NAO utilizada para contar |
| I/J | NAO utilizadas para definir base/S-C |
| K | Tipo da ultima operacao, gravado como motivo |
| M | Data da ultima movimentacao: validacao e apoio ao calculo de N |
| N | Dias sem movimentacao: aging numerico oficial |
| O | Aging antigo nao utilizado |
| U | Unidade responsavel: PROCV pela gestao (codigo ou nome exato) |

O S/C e atribuido pela Gestao publicada do Orlean. Uma unidade
U nao reconhecida nao pode receber S/C com base em I/J.
Retidos e Outlet nao foram alterados.

O campo pedidos mantido no PostgreSQL para compatibilidade vale 1 por
numero B unico em cada snapshot diario. Se o numero B reaparecer em
outros dias, ele entra na soma dos snapshots, mas a contagem de
pacotes unicos da semana usa COUNT(DISTINCT remessa).

N define os filtros 4+ e 11+. Se a formula N nao tiver resultado
salvo no XLSX, o codigo pode derivar a diferenca A-M, sem usar O.

## Validacao antes de alterar historico

Atualizar o repo e copiar os arquivos alterados para a pasta de trabalho.
Rodar na pasta SEM MOV - RETIDO:

    .\.venv\Scripts\python.exe -m unittest discover -s tests -p test_sem_mov_multiplas_abas.py -v
    .\.venv\Scripts\python.exe .\importar_tres_auto.py --dry-run

O novo layout A/B/K/M/N/U precisa existir em todas as abas da fonte.
Se necessario, cole N como valores no XLSX. Conferir a correspondencia
da U com as bases da Gestao Orlean no dry-run.

## Recarga historica: NAO fazer UPSERT sobre dados antigos

Os dados antigos possuem C/I/J/O. Atualizar o codigo nao atualiza
automaticamente o historico no banco. Como a chave UPSERT inclui
base_codigo, misturar dados antigos I/J com U pode duplicar pedidos.

SO EXECUTE A EXCLUSAO depois de confirmar que possui XLSX corrigido
de TODOS os dias do periodo e que o dry-run passou.

Previa SOMENTE leitura, por exemplo:

    .\.venv\Scripts\python.exe .\preparar_recarga_sem_mov.py --inicio 2026-11-23 --fim 2026-11-29

Apos conferir periodo, backups e dados fonte corrigidos:

    .\.venv\Scripts\python.exe .\preparar_recarga_sem_mov.py --inicio 2026-11-23 --fim 2026-11-29 --aplicar
    .\.venv\Scripts\python.exe .\importar_tres_auto.py --dry-run
    .\.venv\Scripts\python.exe .\importar_tres_auto.py --lote 500

O script elimina SOMENTE indicador sem_mov no periodo, faz backup
CSV.GZ antes e libera apenas checkpoints sem_mov. Retidos e Outlet
continuam intactos. O importador bloqueia Sem Mov quando detecta
checkpoint antigo ou registros existentes (evita mistura de layouts).

## Limites de verificacao

O codigo foi revisado no GitHub, mas a planilha modificada do JMS
ainda nao foi testada contra fonte real nem implantada no Render.
Atribuicoes U nao encontradas na Gestao exigem correcao da dimensao.
M e validada pelo importador, mas nao e gravada em coluna autonoma
na tabela de detalhes do banco atual. A data M segue no XLSX original.
