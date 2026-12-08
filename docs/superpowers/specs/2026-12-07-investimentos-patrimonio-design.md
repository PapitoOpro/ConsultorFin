# Investimentos: patrimônio no topo e carteira Clear + B3

## Por quê
A tela Investimentos mostrava muitos números sem dizer se o dono está ganhando ou perdendo. A movimentação
da B3 chega com atraso; as notas de negociação da Clear chegam no dia do pregão.

## Objetivos
- Um número principal: patrimônio (caixa + carteira) contra o dinheiro colocado, com ganho em R$ e %.
- O que explica o ganho: day-trade bruto, taxas e impostos, proventos, variação dos ativos, outros.
- Carteira atualizada pelas notas da Clear e conferida com a movimentação da B3.
- Gráfico logo abaixo do número principal: resultado de cada mês (barras) e acumulado (linha).
- Detalhes (taxas, tabela mensal, notas, importação) recolhidos.

Fora do escopo: cotação em tempo real (o app não chama API externa), preço médio por ativo, IR.

## Abordagens
- **Escolhida (dono, opção A):** patrimônio total contra aportes, com decomposição.
- Descartada: veredito separado por estratégia (day-trade × carteira), sem total.

## Regras
- **Carteira:** última posição B3 (data D) + liquidações com data >= D (a posição de D não inclui as
  liquidações de D). Por data de liquidação L: se L <= última data da movimentação B3, vale a B3 e, havendo
  nota da Clear com essa liquidação, compara por ativo (diferença vira aviso); se L é posterior, valem os
  negócios das notas de ações (compra +, venda −). Outros tipos B3 que mudam quantidade entram direto.
- **Preço:** o mais recente conhecido: nota da Clear (pregão >= data do preço atual) > liquidação B3
  posterior > fechamento da posição.
- **Caixa:** saldo do extrato + líquido das notas ainda não cobertas pelo extrato.
- **Dinheiro colocado:** saldo antes da 1ª linha do extrato + aportes − resgates.
- **Ganho** = patrimônio − dinheiro colocado = day-trade bruto + taxas e impostos + proventos + outros +
  (carteira − aplicado a custo). Sem posição nem nota, a carteira entra a custo.
- Ticker fracionário (final F) da nota conta como o ativo inteiro.

## Decisões do construtor
- Resultado do mês no gráfico = day-trade líquido + proventos + outros (realizado; a variação dos ativos só
  existe no total de hoje).
- O consultor recebe o bloco `patrimonio` em `investimentos`.
