# Retidos — layout de referencia JMS 2026 (2026-12-03)

Arquivo validado por amostra: Estatistica de itens retidos na base (dias corridos)(Detalhes)33620020261201115444.xlsx, exportado em 01/12/2026.

## Mapeamento confirmado

| Coluna | Campo | Uso |
|---|---|---|
| A | Numero da remessa | Uma remessa = um pacote, contada 1 vez por snapshot diario |
| B | Pedidos | NAO USAR para contagem |
| C | Nome da base de entrega | Conferir no PROCV com a gestao |
| D | Codigo da base de entrega | Chave principal do PROCV com a gestao |
| N | Data prevista de entrega | Referencia do aging de atraso |
| U | Tipos de problemas de primeiro nivel | Preservado em motivo com rotulo Nivel 1 |
| V | Tipos de problemas de segundo nivel | Preservado em motivo com rotulo Nivel 2 |
| X | Tempo de retencao | NAO USAR no novo aging |

A data do snapshot e inferida pelas ultimas operacoes do JMS, e deve
ser conferida no --dry-run; N nunca determina o dia do snapshot.

Dias de atraso:
  max(0, data_do_snapshot - data_prevista_de_entrega_N)
(em dias corridos, pela parte de data, desconsiderando horario).
Se a entrega ainda nao venceu, o aging e 0. Corte 4+ = 4 ou mais dias
apos data prevista. Corte 11+ = 11 ou mais dias apos data prevista.

Na base PostgreSQL o campo pedidos recebe 1 por remessa unica do dia;
o campo aging_valor recebe dias apos data prevista e aging_label
inclui a propria data prevista para auditoria.
Os dois tipos de problemas ficam no campo motivo como
'Nivel 1: ... | Nivel 2: ...'. A tabela atual nao tem colunas separadas
para motivos U/V ou data prevista N.

Na atribuicao do S/C, D e preferido; C e usado para conferir o nome
e pode resolver codigo apenas se D estiver vazio e C for unico no
cadastro. Se C aponta inequivocamente outra base, o importador bloqueia.
O codigo do gestor vem da gestao, sem usar supervisor do proprio
arquivo JMS para substituir vinculo nao encontrado.

## Atualizacoes realizadas no repositorio

- importar_excel.py: A/C/D/N/U/V, unique A, overdue N, motivo U/V
- importar_tres_auto.py: nova versao de checkpoint para Retidos; protege
  o banco contra reenvio de registros antigos com novas chaves
- arquivos.py e calcular_percentuais_outlet.py: numeradores contam
  remessas distintas para Sem Mov e Retidos, nao valores da coluna B
- app.py: textos explicam atraso depois da data prevista
- tests/test_retidos_data_prevista.py: cenarios de remessa duplicada,
  coluna B = 999 (nao usada), data prevista N e PROCV C/D
- preparar_recarga_retidos.py: previa, backup e exclusao apenas de
  registros com indicador='retidos' no periodo, preservando Sem Mov e Outlet.

## Executar os testes e validar dados antes da carga

Atualizar repo e copiar os arquivos alterados para o PC J&T.
Executar na pasta SEM MOV - RETIDO:

    .\.venv\Scripts\python.exe -m unittest discover -s tests -p test_retidos_data_prevista.py -v
    .\.venv\Scripts\python.exe .\importar_tres_auto.py --dry-run

Nao executar a recarga se os testes falharem, se alguma data do
arquivo Retidos estiver inferida incorretamente, ou se a Gestao
apresentar divergencia nao resolvida.

## Substituicao de dados antigos

O historico Retidos ainda importado pela regra B/X nao muda sozinho.
Nao sobrepor a carga: remessas com responsavel/base divergentes podem
coexistir devido a chave UPSERT que inclui a base.

Verificar a previa sem modificar o banco:

    .\.venv\Scripts\python.exe .\preparar_recarga_retidos.py --inicio 2026-11-27 --fim 2026-11-30

APENAS quando todas as fontes novas da faixa estiverem presentes,
validadas e o backup tiver sido planejado, executar --aplicar.
A operacao faz backup CSV.GZ, exclui apenas indicador='retidos' na
faixa e reabre apenas checkpoints Retidos. Nunca apaga Sem Mov/Outlet.
O importador bloqueia cargas mistas de versoes novas e antigas.

Nao confundir dias apos data prevista do JMS com SLA contratual formal;
a equivalencia da data prevista ao compromisso oficial requer validacao
operacional. Os valores no Render nao estao atualizados ate reimportacao,
deploy do backend e expiracao do cache.
