# Volumetria Outlet para % do NOVO Sem Mov / Retidos

Fonte: Análise do volume de negócios do outlet (novo)(Resumo)33620020261203153616.xlsx
e copia com (1) no nome. Ambos sao o MESMO relatorio; importar uma vez.

## Formula operacional confirmada pelo indicador atual

- Denominador por data/base = Quantidade coletada (J) + Quantidade com saída para entrega (M).
- Sem Mov 4+ = quantidade de remessas distintas por snapshot diario com aging_dias > 3.
- Retidos 4+ = quantidade de remessas distintas por snapshot diario com atraso_dias > 3.
- Taxa diaria = 100 * (numerador / denominador).
- Semana ou mes = 100 * SUM(numeradores) / SUM(denominadores) para as mesmas datas e bases; nunca media aritmetica de percentuais.

IMPORTANTE: o relatorio tem TODAS as regionais GP, nao somente Orlean.
Franqueado GP-PA nao e sinonimo de RM Orlean.
A vinculacao ao Orlean e feita pela Gestao de colaboradores publicada, por codigo de base.
Tambem devem ser excluidas as arbitragens finalizadas conforme a regra da Central.
Nao publique a view de PREVIA como KPI final sem essas etapas.

## Auditoria desta fonte

- Periodo: 23/11/2026 a 02/12/2026.
- 4.227 linhas; 441 bases distintas; 10 dias; sem duplicidades data+base.
- Coletada (J): 638.275.
- Expedida: 687.793.
- Recebida: 4.695.276.
- Saida para entrega (M): 5.210.223.
- Entregue com assinatura: 4.060.332.
- Denominador J+M nacional: 5.848.498.
- Franqueado GP-PA, nao filtrado por RM: coleta 6.845 + saida 1.373.442 = 1.380.287.

O script verifica automaticamente todas as contagens acima para exportes com timestamp 20261203153616.
Se houver divergencia, a importacao e bloqueada.

## Passos no PowerShell

    $repo = "C:\Users\J&T Cliente\Documents\Dashboard\SEM MOV - RETIDO - ATUALIZADO"
    $destino = "C:\Users\J&T Cliente\Documents\Dashboard\SEM MOV - RETIDO"
    cd $repo
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw "Falha git pull" }
    Copy-Item ".\importar_volume_reconstrucao.py" $destino -Force
    New-Item -ItemType Directory "$destino\sql" -Force | Out-Null
    Copy-Item ".\sql\volume_reconstrucao_v1.sql" "$destino\sql\" -Force
    New-Item -ItemType Directory "$destino\tests" -Force | Out-Null
    Copy-Item ".\tests\test_importar_volume_reconstrucao.py" "$destino\tests\" -Force
    cd $destino

Teste local sem banco:

    .\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_importar_volume_reconstrucao.py" -v

Previa dos dados (faz leitura APENAS do XLSX pequeno de Outlet; NENHUM Sem Mov/Retidos):

    .\.venv\Scripts\python.exe .\importar_volume_reconstrucao.py

Se nao encontrar o relatorio em dados ou Downloads, passar --arquivo com caminho completo
ao XLSX original, por exemplo:
    .\.venv\Scripts\python.exe .\importar_volume_reconstrucao.py --arquivo "C:\Caminho\arquivo.xlsx"

APLICAR somente depois que os totais e as datas da previa conferirem:

    .\.venv\Scripts\python.exe .\importar_volume_reconstrucao.py --aplicar

Se necessario, usar --arquivo tambem com --aplicar.
Sera criada exclusivamente jt_reconstrucao.volume_diario; NAO altera public.*.
Cada arquivo recebe hash SHA-256 e nao duplica se for reexecutado.
Se mesmo periodo/base ja tiver outro hash, bloqueia para evitar sobreposicao incorreta.

## Verificacao SQL apos importacao

    SELECT COUNT(*) AS linhas, MIN(data), MAX(data),
           SUM(coletada) AS coleta, SUM(saida_entrega) AS saida,
           SUM(coletada+saida_entrega) AS volume
    FROM jt_reconstrucao.volume_diario;

View diagnostica (ainda sem validacao Gestao/Arbitragem):

    SELECT data, base_codigo, volume_operacional,
           sem_mov_4_mais, percentual_sem_mov_previa,
           retidos_4_mais, percentual_retidos_previa
    FROM jt_reconstrucao.previa_percentuais_volume
    WHERE base_codigo = '961360'
    ORDER BY data;

Esses percentuais sao de PREVIA. A tabela nova Sem Mov guarda codigo base apenas
quando U contem codigo explicito; unidades U com nome precisam de PROCV
na Gestao, e arbitragem finalizada precisa ser excluida antes de publicar
os KPIs no dashboard. NAO publicar percentuais iguais a zero para dados
sem correspondencia; a view devolve NULL.
