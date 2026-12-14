# Casamento fatura × pagamento na tela Importar

## Por quê
O dono não sabe onde casar o pagamento do banco com a fatura do cartão: hoje isso só existe
escondido em Lançamentos ("Casar pagamento" na linha da fatura, aviso na linha do pagamento).
O casamento automático (`casar_automaticamente`) roda em silêncio após cada importação.

## Objetivo
Deixar o procedimento visível e num lugar só: a tela Importar.

- Não-objetivos: mudar a regra de casamento (valor exato, vencimento ± 7 dias, parcial manual);
  remover os botões de Lançamentos (ficam como atalho).
- Anti-objetivo: casar algo sem o dono ver; poluir a tela Importar quando não há pendência.

## Abordagens
- **A (escolhida):** bloco fixo "Faturas e pagamentos" na tela Importar + resumo do casamento no
  resultado de cada importação. Pendência fica sempre à vista.
- B: só no resultado da importação. Some ao sair da tela; descartada.
- C: etapa obrigatória no assistente de importação. Atrito em toda importação; descartada.

## Design
1. **Bloco "Faturas e pagamentos" (Importar)**, só aparece se houver pendência:
   - Faturas a pagar com vencimento já dentro da janela (vencimento − 7 dias ≤ hoje): cada uma
     com os pagamentos compatíveis (`propor_pagamentos`, inclusive parciais com selo "parcial")
     e botão **Casar**; sem candidato: "nenhum pagamento no extrato ainda".
   - Pagamentos de fatura do banco sem casamento: com fatura compatível → **Casar**; sem fatura →
     "sem fatura importada — conta como despesa" + atalho para enviar o PDF.
   - Casar via HTMX, troca só a linha; erros de `PagamentoInvalido` aparecem na própria linha.
2. **Resultado da importação de extrato:** seção "Faturas" listando o que
   `casar_automaticamente` casou (fatura, data, valor, **Desfazer**) e quantas pendências restam,
   com link para o bloco.
3. **Importação de fatura (PDF):** após confirmar, volta para Importar com aviso
   "Fatura importada" + situação do pagamento (casado automaticamente / aguardando extrato /
   escolha o pagamento) e link "Ver lançamentos da fatura" (destino atual).
4. `casar_automaticamente` passa a devolver as faturas casadas (não só a contagem) para alimentar
   os itens 2 e 3.

## Decisões minhas (conferir)
- Pagamentos sem fatura só entram no bloco se forem dos últimos 90 dias (evita pendência eterna,
  ex.: "FATURA PAGA Passai" de agosto).
- Fatura com vencimento a mais de 7 dias no futuro não aparece (ainda não dá para ter pagamento).
- Item 3 muda o destino após importar fatura: de Lançamentos para Importar (link mantido).

## Para quem implementar
Nomes de rotas/templates, consulta das pendências (domínio em `faturas_pagamento.py`, SQL em
`repo/`), testes de rota e domínio; sem dado real nos testes.
