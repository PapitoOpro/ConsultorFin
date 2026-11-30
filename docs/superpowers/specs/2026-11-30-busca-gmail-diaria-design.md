# Busca diária no Gmail (faturas e notas da Clear)

Data: 30/11/2026. Tamanho: mudança pequena.

## Intenção

Hoje o dono precisa pedir a importação no chat, e o pedido nem sempre é entendido de primeira.
A VPS passa a buscar sozinha, todo dia, sem pedido.

**Não objetivos:** extratos de banco e planilhas `.xlsx` da Clear (seguem manuais); importar fatura
sem conferência; notificação fora do painel.

## Abordagens

1. **`systemd timer` (escolhida):** pouco código, independe do Claude e do serviço web; exige
   instalar a unidade uma vez na VPS.
2. Agendador dentro do app: nada a instalar, mas consome o limite de memória do serviço e precisa
   evitar repetição após reinício.
3. Claude agendado: para quando o login cai e consome o plano.

## Desenho

- Um módulo próprio (`python -m app.busca_diaria`) executa, para o mês anterior e o atual, a
  busca de faturas e a de notas já existentes. A falha de uma não impede a outra. Fica fora da CLI
  do consultor porque os testes exigem que todo comando de escrita dela exista também no chat.
- Faturas entram na fila; a confirmação continua em Importar. Notas são importadas direto, sem
  confirmação, com a senha do cofre.
- O resultado da última execução (data e hora, contagens, mensagens de falha em português,
  `limite_atingido`) é gravado em `configuracoes`. Só contagens: nada de assunto, remetente,
  nome de arquivo ou texto de exceção.
- A tela Importar mostra essa última busca, e destaca falha (acesso ao Gmail expirado), nota sem
  senha, nota ilegível e execução atrasada (mais de 36 horas).
- `consultorfin-gmail.service` (oneshot, usuário `ubuntu`, limite de memória) e
  `consultorfin-gmail.timer`: diário às 07:00 de America/Sao_Paulo, com `Persistent=true`.
  Arquivos versionados no repositório, instalação descrita no README.
- Chat: a nota do modo chat passa a explicar que a busca é diária e que "importar faturas",
  "dados da Clear" ou "notas" significa chamar `gmail-buscar` e `gmail-notas` direto (com o cartão
  Confirmar), informando em seguida o que só entra pelo painel. O `CLAUDE.md` (modo consultor)
  passa a citar `gmail-notas`.
- A rotina agendada **não** entra no porteiro do chat.

## Restrições

- Gmail somente leitura; nenhuma IA na execução agendada.
- Repetir a busca não duplica (fila por mensagem/anexo; nota por número e data). Faturas puladas
  não voltam; pendentes com mais de 7 dias são recriadas pela busca.
- Repositório público: nenhum dado real nos testes.
- Não tocar no container da porta 8000.

## Testes

pytest para a rotina (sucesso, falha parcial, falha de acesso, janela na virada do ano),
para a exibição na tela Importar e para o texto do chat. README e `docs/PASSO-A-PASSO.md`
atualizados.

## A critério de quem implementa

Formato do registro e aparência do aviso (seguindo o tema atual).
