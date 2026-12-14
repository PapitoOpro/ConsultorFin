# Card "Até o fim do mês" (Início)

Data: 14/12/2026. Substitui o card "Saldo projetado" da Início.

## Motivo

O dono só lança as entradas do mês atual. A projeção de 3, 6 ou 12 meses somava as despesas futuras
(contas fixas e parcelas) sem nenhuma receita, então a linha só descia e não servia para decidir nada.
O número final do mês já está no bloco do topo ("Saldo projetado no fechamento"); faltava mostrar
**quando** o dinheiro aperta dentro do mês.

## Regras

- Período: de hoje ao último dia do mês atual, sempre, independente do mês escolhido no topo.
- Base igual à do primeiro mês de `projetar`: saldo atual das contas não-cartão + pendentes até o fim
  do mês (inclusive estimados e os de contas cartão). O último ponto bate com o primeiro mês da projeção.
- Pendentes vencidos pesam no dia de hoje e aparecem como "vencida em DD/MM/AAAA".
- Um ponto por dia (saldo ao fim do dia); gráfico em degraus, marcador só nos dias com movimento.
- Frase: primeiro dia negativo e a maior saída desse dia ("Fica negativo em 20/12, quando vence X (R$ Y)")
  mais o menor saldo; "O saldo já está negativo hoje" se já começa negativo; "Fica positivo até 31/12; o
  menor saldo é …" quando não fica negativo; "Nada previsto até 31/12" sem pendentes.
- Lista: até 8 itens por data (no mesmo dia, maiores saídas primeiro), com conta e "estimado"; o resto
  vai para Lançamentos › A pagar.

## Fora do escopo

- A projeção de vários meses continua no consultor (`projecao`) e no JSON da Início; só o card saiu da tela.
- O seletor de horizonte (3/6/12) fica, porque Parcelas futuras ainda o usa.

## Código

`app/dominio/fim_do_mes.py` (cálculo, frase e JSON), chave `fim_do_mes` em `painel.dados_graficos`,
card em `templates/inicio/index.html`, `area(..., diario)` em `static/js/graficos.js`.
Testes: `tests/test_fim_do_mes.py` e `tests/test_web_inicio.py`.
