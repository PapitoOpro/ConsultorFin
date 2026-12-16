# ConsultorFin: passo a passo

Guia de uso. O painel roda no seu computador (ou na sua VPS) e não faz chamadas externas. Se você usar o consultor (seção 8), o que ele consulta é processado pelo Claude, na nuvem. O Gmail (seção "Faturas do Gmail") é opcional e somente leitura.

## 1. Abrir o painel

**Windows (jeito fácil):** dê dois cliques em `iniciar.bat`, na pasta do projeto. Na primeira vez ele prepara o ambiente sozinho (precisa de internet e do Python 3.11 ou superior); nas próximas abre direto, e o painel aparece no navegador em http://localhost:8000. Para encerrar, feche a janela preta. Se a porta 8000 estiver ocupada, use `iniciar.bat 8001` pelo terminal. Dica: clique com o botão direito em `iniciar.bat`, escolha "Enviar para" e depois "Área de trabalho (criar atalho)".

Você não precisa ativar o ambiente (`activate`) nem mexer na permissão de scripts do PowerShell.

**Pelo terminal (Linux/macOS ou se preferir):**
1. Na pasta do projeto: `python -m venv .venv` e `.venv/bin/pip install -r requirements.txt` (no Windows: `.venv\Scripts\python -m pip install -r requirements.txt`), só na primeira vez.
2. Inicie: `.venv/bin/python -m uvicorn app.main:create_app --factory --port 8000` (no Windows: `.venv\Scripts\python -m uvicorn app.main:create_app --factory --port 8000`).
3. Abra http://localhost:8000 no navegador.

Seus dados ficam em `data/consultorfin.db`. Para fazer backup, copie esse arquivo.

## 2. Cadastrar suas contas e cartões

Em **Cadastros** (seção **Contas e cartões**), em **Nova conta ou cartão** (ou na tela **Importar**, no formulário de conta):

- **Nome**: por exemplo "Itaú CC".
- **Tipo**: corrente, poupança, cartão ou carteira.
- **Saldo inicial** e **Data do saldo inicial**: o saldo da conta **no dia do primeiro lançamento que você vai importar**. Se o extrato começa em 25/07, informe o saldo de 24/07 (o extrato do Itaú mostra essa linha como "SALDO ANTERIOR").

Cadastre as duas contas correntes e os cartões que você usa. Cartões não entram no "Saldo total".

## 3. Importar o primeiro extrato (Itaú, OFX ou CSV)

1. No internet banking do Itaú, baixe o extrato da conta corrente em **OFX** (recomendado: vem direto do banco, sem conversão), de dias inteiros (não corte um dia ao meio). Alternativa: baixe em Excel e salve como **CSV** (o que funcionava antes).
2. Abra **Importar**, escolha a **Conta de destino** e envie o arquivo (**Ver prévia**).
3. Confira a prévia: todas as linhas já formatadas (R$ e DD/MM/AAAA), erros de leitura destacados e o resumo (novos / já existentes / erros). Se quiser, escolha a **categoria** de cada linha ali mesmo (vale só para lançamentos novos; sem escolha, valem as regras automáticas). Nada é gravado ainda.
4. Clique em **Confirmar importação**.
5. Na tela de resultado, veja a **Conciliação de saldo**:
   - "Saldo confere com o banco": o saldo calculado bate com os saldos do extrato. É o resultado esperado.
   - Se aparecer uma data de divergência, há lançamento faltando ou duplicado a partir daquele dia.
   - Se o app avisar que há lançamentos **anteriores à data do saldo inicial**, use **Ajustar saldo inicial da conta** (o saldo anterior do extrato aparece como sugestão) e envie de novo.

**O que muda na conferência de saldo com OFX**
- O CSV traz um saldo por dia; o OFX do banco traz **um só saldo**, da hora em que você baixou o arquivo. Por isso, em vez de "Saldo confere", você pode ver uma caixa informativa: "Saldo do banco em DD/MM/AAAA ... O arquivo cobre até DD/MM/AAAA ... O saldo calculado está R$ X acima/abaixo do saldo do banco". Não é erro: movimentos depois da última data do arquivo, como rendimentos, podem explicar uma diferença pequena.
- O OFX não traz o saldo anterior. O app calcula um valor **estimado** a partir do saldo do banco. Se o saldo do banco for de uma data depois do fim do arquivo, o valor não é preenchido (ele não inclui os movimentos do intervalo): confira o saldo no internet banking ou use o saldo anterior de um extrato CSV. Se você usar a estimativa como saldo inicial, o app não diz "confere" na mesma importação, pois seria circular.
- O app sugere a conta pelo número que vem no arquivo, se o "Final da conta" cadastrado combinar: digite os últimos dígitos como aparecem no fim do número da conta no arquivo do banco (no OFX, o fim do ACCTID).
- Você pode importar o mesmo período em OFX depois do CSV (ou o contrário) sem duplicar lançamentos.

Importar o mesmo arquivo, ou outro com período sobreposto, não duplica lançamentos.

Outros bancos ou formatos: se o app não reconhecer o arquivo, ele mostra o **Mapeamento de colunas** (data, descrição, valor). Aceita OFX, CSV e Excel (.xlsx), não .xls. Arquivos OFC e OFX de cartão de crédito são recusados com uma mensagem; para o Itaú, baixe o OFX da conta corrente. Fatura de cartão em PDF tem passo próprio: veja a seção "Importar fatura do cartão".

### Desfazer uma importação
Em **Histórico de importações**, o botão **Desfazer** aparece só na importação mais recente de cada conta. Para desfazer uma mais antiga, desfaça antes as mais novas.

## Importar fatura do cartão

**O que você precisa:** o PDF da fatura, baixado do app ou site do emissor, e a senha do PDF (se ele tiver). Emissores suportados: Itaú, Porto e Mercado Pago. PDF escaneado (foto) não é lido.

**Passo a passo** (tela **Importar**, bloco **Importar fatura do cartão (PDF)**):
1. Escolha o arquivo e digite a senha, se houver. A senha só é usada para abrir o arquivo; ela só é guardada se você marcar **Lembrar a senha deste cartão** (veja "Senhas de PDF guardadas").
2. Clique em **Ver prévia da fatura**. Nada é gravado ainda.
3. **Conferência do total:** o app soma os itens, tira créditos e estornos, soma encargos e compara com o total impresso na fatura. Se aparecer **Divergente**, algum item pode ter sido lido errado; confira antes de confirmar.
4. **Conta-cartão:** se já existe uma conta de cartão com o mesmo final, a fatura vai para ela. Se não existe, marque **Criar conta-cartão** para criá-la.
5. **Categoria item a item:** o app sugere categorias: suas regras, depois as categorias que você já usou nesse cartão (descrição igual na fatura anterior) e, por último, a do banco. Altere o que quiser.
6. Clique em **Confirmar importação**.

**Depois de importar**
- Você volta para a tela **Importar**, com um aviso da situação do pagamento: já casado, "escolha o pagamento" ou "o pagamento ainda não está no extrato". O link **Ver lançamentos da fatura** abre a fatura em Lançamentos.
- **Faturas e pagamentos:** no topo da tela **Importar** aparece este bloco sempre que há algo para resolver: faturas a pagar (vencidas há até 90 dias ou que vencem até 7 dias à frente) com os pagamentos do banco que combinam, cada um com o botão **Casar**, e pagamentos de fatura dos últimos 90 dias que nenhuma fatura a pagar combina (eles contam como despesa; se a fatura não foi importada, envie-a). Sem pendência, o bloco não aparece.
- Em **Lançamentos**, a fatura aparece como uma linha (**Fatura <cartão> · venc. dd/mm**, com selo **a pagar** ou **paga**). Clique na linha para expandir os itens; em cada item você escolhe a categoria, e pode marcar vários e categorizar de uma vez.
- **Parcelas previstas:** compras parceladas geram as parcelas dos meses seguintes como previstas. Elas aparecem na aba **A pagar** de **Lançamentos** (com o selo **prevista**, valor estimado, sem **Marcar como pago**) e na projeção; contam como vencidas quando a data passa: servem para prever a dívida dos próximos meses. Quando a parcela chega numa fatura seguinte, a prevista é baixada sozinha.
- **Prevista que não apareceu na fatura:** se a fatura do mês foi importada e não trouxe uma parcela prevista (compra cancelada, quitada antes, renegociada ou fatura de um mês anterior que você não importou), a prevista passa a aparecer em Lançamentos com o selo **não apareceu na fatura**. Abra **Ações** e clique em **Descartar** para apagar só essa parcela; ou importe a fatura que faltou e ela é baixada sozinha.
- **Casar o pagamento:** quando a saída da fatura aparece no extrato da conta corrente com o **valor exato** do total impresso (até 7 dias do vencimento) e só uma fatura combina, o app casa sozinho, ao importar o extrato ou a fatura; o resultado da importação do extrato mostra o que foi casado, com **Desfazer**, e quantas pendências restam. Nos demais casos, use **Casar** no bloco **Faturas e pagamentos** da tela Importar (ou **Casar pagamento** na linha da fatura, em Lançamentos). Casado, o pagamento deixa de contar como despesa (as compras já contam pelos itens) e a fatura vira **paga**. Pagamento não casado continua contando como despesa, com um aviso na linha.
- **Pagamento parcial:** se você pagou menos que o total (o resto foi financiado), **Casar pagamento** (em Lançamentos) lista as saídas de valor menor, com o selo **parcial**; no bloco **Faturas e pagamentos** aparecem só as linhas marcadas como pagamento de fatura. Ao confirmar, a fatura fica paga; o restante aparece como saldo financiado na fatura seguinte e não é contado de novo como gasto. O app nunca casa pagamento parcial sozinho.
- **Valor da linha x total a pagar:** a linha da fatura soma só o consumo lido (itens, créditos e encargos). O total a pagar é o impresso no PDF, que pode incluir o saldo financiado do mês anterior; é com ele que o pagamento do banco é comparado.
- **Nunca marque a fatura como paga à mão.** A fatura só fica paga casando o pagamento do banco (bloco **Faturas e pagamentos** na tela Importar, ou botão **Casar pagamento** na linha da fatura, em Lançamentos). Na aba **A pagar**, a linha da fatura não tem **Marcar como pago**: use **Casar pagamento** na própria linha. Se você ainda não importou o extrato com o pagamento, importe-o primeiro. Desfazer a importação desse extrato volta a fatura para **a pagar**.
- **Reimportar ou substituir:** o mesmo PDF não duplica. Se o emissor gerar uma versão diferente da fatura do mesmo mês, marque **Substituir a fatura existente deste mês**; as categorias já escolhidas nos itens iguais são mantidas.

**Gasto por categoria x saídas:** o gasto por categoria segue a **data da compra** no cartão. As **saídas** seguem a **data do pagamento** (quando o dinheiro sai da conta). Por isso os dois números podem ser diferentes no mesmo mês.

**No consultor (Claude Code):** peça "mostra minhas faturas", "mostra as faturas do cartão X" (filtro por conta: `faturas --conta ID`) ou "mostra os itens da fatura 1". Na lista, `divergencia_sentido` diz se o total impresso ficou **acima** ou **abaixo** da soma dos itens (ou **zero**). Ele só consulta e sugere categorias; a importação do PDF, a escolha da categoria de cada item, casar o pagamento e descartar uma prevista são no painel. Ele recusa marcar a fatura como paga (`pagar`). O consultor recusa PDF de propósito: a senha do PDF nunca passa pelo Claude.

## Faturas do Gmail (opcional)

Em vez de baixar cada fatura à mão, peça ao consultor: "pesquisar faturas de 10/2026" (aceita um mês ou um intervalo, até 50 e-mails por busca). Ele busca no Gmail os e-mails de fatura (Itaú, Nubank, Porto, Mercado Pago), baixa os PDFs e monta uma **fila na tela Importar**.

- Cada item mostra emissor, final do cartão e vencimento (o que vier no e-mail; o resto aparece como "não identificado"). Faturas já importadas vêm marcadas, com **Pular** como padrão.
- **Importar** abre o fluxo normal de fatura (prévia e confirmação). Se a senha estiver guardada, ela é usada sozinha; senão você a digita. **Pular** descarta o item sem gravar nada.
- **Nubank:** o e-mail é reconhecido e entra na fila, mas o app ainda não lê o PDF da Nubank (só Itaú, Porto e Mercado Pago). Use **Pular** nesses itens.
- Pendentes e PDFs temporários expiram em 7 dias. Nenhuma fatura é importada sem o seu clique.
- **Busca automática (VPS):** todo dia às 07:00 o sistema busca sozinho as faturas e as notas da Clear do mês anterior e do atual. Faturas entram na fila; notas são importadas sem confirmação. No topo da tela Importar aparece a última busca, com aviso se o acesso ao Gmail falhar, se alguma nota não abrir ou se a rotina estiver parada há mais de 36 horas. No chat, "importar faturas e dados da Clear" faz a busca na hora (um botão **Confirmar** para cada uma). Uma fatura pendente que expira volta à fila enquanto o e-mail estiver nesse período.
- O acesso é somente leitura (o app não envia, apaga nem marca e-mails). Configuração única: [GMAIL-CONFIGURACAO.md](GMAIL-CONFIGURACAO.md). Se o acesso expirar, o consultor avisa.

## Senhas de PDF guardadas

Na importação da fatura, marque **Lembrar a senha deste cartão**: depois que o PDF abre com a senha digitada, ela é guardada cifrada (AES-256-GCM) por emissor e final do cartão. Nas próximas faturas (upload ou fila do Gmail) o app tenta as senhas guardadas e vai direto para a prévia; se nenhuma abrir, pede a senha. Senha errada nunca é guardada.

- A chave fica em `data/senhas.key`, fora do banco e do Git. Faça backup junto com o banco: sem ela as senhas guardadas não abrem.
- Em **Importar**, o bloco **Senhas guardadas** lista só emissor e final, com **Esquecer**.
- O consultor nunca lê a chave nem as senhas. Senha de holerite não é guardada.

## Importar holerite

**O que faz:** lê o PDF do holerite (Adiantamento, Folha Mensal, 13º salário e Recibo de Férias; rescisão, complementar e PLR são recusados). No recibo de férias, a competência é o mês do início do gozo e a entrada prevista cai 2 dias antes dele, guarda os itens (proventos e descontos) e liga o líquido ao crédito do extrato, ou cria uma entrada prevista.

**Passo a passo** (tela **Importar**, bloco **Importar holerite**):
1. Escolha o PDF (e a senha, se houver) e a conta que recebe o salário.
2. Clique em prévia. Nada é gravado ainda.
3. **Como ler a prévia:** confira competência e tipo; a conferência compara a soma dos itens com os totais impressos (se aparecer divergência, algum item pode ter sido lido errado); escolha o crédito do extrato com o valor exato do líquido, ou deixe sem vínculo para ficar como previsto; ajuste a categoria de cada item.
4. Confirme. O mesmo PDF não duplica; um PDF diferente da mesma competência pede confirmação para substituir.

**Privacidade:** os valores ficam só no seu computador; o nome do arquivo não é guardado. No consultor (Claude Code) só há consulta: "mostra meus holerites", "quanto paguei de pensão em 2026?" (`holerites --item`). A importação é só pelo painel.

## Investimentos (extrato da corretora Clear)

Módulo separado das finanças do dia a dia: não entra em saldo, projeção nem gastos.

1. Na Clear, exporte o extrato da conta em Excel (.xlsx).
2. No painel, vá em **Importar → Investimentos** (ou direto em **Investimentos**) e envie o arquivo. Reenviar um período já importado não duplica nada.
3. Opcional: na B3 (Área do Investidor), baixe a posição de custódia (`posicao-….xlsx`) e envie no mesmo lugar. O app reconhece o tipo sozinho, guarda um retrato por data (reenviar o mesmo dia substitui) e mostra a **Carteira atual** com quantidade e valor a preço de fechamento.
4. Opcional: baixe também a movimentação (`movimentacao-….xlsx`) e envie no mesmo lugar. Reenviar não duplica. Os rendimentos aparecem no aviso da importação (o dinheiro já entra pelo extrato da Clear) e os contratos futuros são ignorados.
5. A tela **Investimentos** tem duas abas no mesmo menu: **Resumo** e **Lançamentos** (lista completa por mês, filtrável por categoria). O Resumo abre com o **Patrimônio na corretora** (caixa + carteira) comparado com o que você colocou (aportes menos resgates): ganho ou perda em R$ e %, e ao lado o que explica o resultado (day-trade, taxas e impostos, proventos, variação dos ativos). Logo abaixo, o resultado de cada mês com o acumulado, a carteira e o day-trade dia a dia. Taxas e impostos, a tabela mês a mês, as notas e a importação ficam recolhidos no fim da tela.

**Carteira atual:** parte da última posição da B3 e soma o que liquidou depois. Até onde a movimentação da B3 vai, vale a B3 e as notas de negociação da Clear são conferidas com ela (a tela avisa se não baterem); depois disso, valem as notas da Clear, que chegam no dia do pregão. A nota traz o nome de pregão (ex.: "EMPRESA PN N1"), não o código: o app aprende o código comparando as quantidades com a B3 ou, para um ativo novo, pelo nome e classe. O preço é o mais recente conhecido (nota, liquidação ou fechamento da posição); o app não busca cotação na internet. O caixa já desconta as notas ainda não liquidadas.

Não há preço médio por ativo. No consultor, pergunte "como estão meus investimentos?".

**Notas de negociação (Gmail):** a Clear envia a nota de cada dia operado por e-mail (PDF com senha). Na tela **Investimentos**, em *Notas de negociação*, guarde uma vez a senha dos PDFs (fica cifrada, nunca é exibida nem vai para o Claude). Depois peça ao consultor "importa as notas da Clear de novembro": ele busca no Gmail e importa sozinho, sem duplicar (cada nota é única por número e data). A tela lista as notas (ajuste, custos, IRRF e líquido). O extrato chega 1 dia útil depois: enquanto um dia não aparece nele, o day-trade desse dia vem da nota e já entra nos totais, no calendário e nas estatísticas (a tela avisa quais dias são provisórios); quando o extrato cobre o dia, a nota deixa de contar, sem somar duas vezes. O saldo em caixa segue só o extrato. São lidos os layouts de futuros (BM&F: mini-índice e dólar) e de ações/ETFs/FIIs à vista (Bovespa); um PDF pode trazer mais de uma nota. Para as ações, enquanto o extrato não cobre o dia, a compra entra em "aplicado em ativos" a custo.

**Cripto (Hyperliquid):** a aba **Cripto**, ao lado de Resumo e Lançamentos, mostra a carteira na Hyperliquid em dólar: patrimônio e composição, resultado em 24 horas, 7 dias, 30 dias e desde o início, a evolução do valor da conta, as posições abertas (lado, alavancagem, preço de liquidação e resultado) e os trades encerrados (acerto, payoff, taxas e funding, resultado por ativo e o histórico). Não há nada para importar: um robô na VPS lê a carteira só pelo endereço público, a cada hora, e o painel mostra a última leitura. Se a leitura passar de 3 horas, a aba avisa. Esses valores não entram em saldo, projeção, gastos nem no patrimônio da Clear.

## 4. Organizar os lançamentos

Em **Lançamentos**:

- **Filtros**: período, conta, categoria, tipo, status e busca no texto da descrição. As parcelas previstas de fatura não aparecem aqui (ficam na aba **A pagar**), salvo as que não apareceram na fatura. Os quatro cartões de total no topo (**Entradas**, **Saídas**, **Resultado líquido** e **Pendentes no filtro**) acompanham o filtro.
- **Categoria**: escolha direto na linha, ou marque várias linhas (ou **Marcar todas as linhas da página**, na caixa do cabeçalho da tabela) e use **Categorizar selecionados em**; o contador ao lado diz quantas linhas estão marcadas.
- **Menu Ações** (botão **Ações** no fim de cada linha): reúne o que se faz com aquele lançamento.
  - **Criar regra**: gera "sempre que a descrição contiver X, categoria Y" e aplica nos lançamentos ainda sem categoria.
  - **Marcar tipo**: marque como **transferência** (movimento entre suas contas, não conta como gasto), **pagamento de fatura** ou **ajuste de saldo** (corrige a diferença com o banco: entra no saldo, mas não conta como entrada nem saída). Se o pagamento estiver casado com uma fatura importada, ele não conta como gasto; sem casar, conta como despesa.
  - **Marcar como pago**: aparece nos lançamentos pendentes; informe o valor real e a data.
  - **Excluir**: aparece só nos lançamentos manuais avulsos; os importados não podem ser excluídos aqui, e os de conta fixa/receita recorrente se removem com **Pular este mês** (ou **Desativar** em Cadastros).
- **Novo lançamento**: o botão no topo da página abre o formulário **Novo lançamento** (modos **À vista**, **Parcelado em N** e **Repetir todo mês**), para o que não está em nenhum extrato.
- Em telas pequenas (celular), a data, a conta, o tipo e o valor aparecem sob a descrição; arraste a tabela para o lado para ver a categoria e o menu **Ações**.

### Organizar as categorias

> **Backup antes de atualizar:** Antes de atualizar para esta versão, copie o arquivo `data/consultorfin.db` para outro lugar como backup; a atualização reorganiza as categorias automaticamente.

Em **Cadastros › Categorias** ficam todas as categorias, em dois níveis: categoria › subcategoria. As abas **Entradas** e **Saídas** separam o que é dinheiro que entra do que é dinheiro que sai. A lista inicial vem da tabela em `docs/categorias-padrao.md`; você pode alterá-la à vontade.

- **Adicionar categoria**: na aba desejada, digite o nome e clique em **Adicionar categoria**. Ela nasce com o tipo da aba.
- **Adicionar subcategoria**: dentro da categoria, digite o nome e clique em **Adicionar subcategoria**. Não existe subcategoria dentro de subcategoria.
- **Renomear**: altere o nome e clique em **Renomear**. Lançamentos, contas fixas e regras que usam a categoria continuam ligados a ela.
- **Mover uma subcategoria**: escolha a nova categoria e clique em **Mover**. Só dá para mover para uma categoria do mesmo tipo.
- **Mudar o tipo** de uma categoria (entrada ou saída): o tipo de todas as subcategorias muda junto. O tipo só decide quais categorias os formulários oferecem (valor positivo oferece categorias de entrada; negativo, de saída). Nada que já está categorizado é alterado.
- **Nomes**: de 1 a 80 caracteres, sem caracteres de controle. Não pode haver dois nomes iguais no mesmo lugar, sem diferenciar maiúsculas, acentos nem espaços nas pontas.
- **Excluir**: é recusado se a categoria tem subcategorias (exclua ou mova-as antes). Se a categoria está em uso (lançamentos, contas fixas ou regras automáticas), a tela mostra quantos itens serão afetados e você escolhe: **Substituir por** outra categoria do mesmo tipo (tudo é passado para ela, inclusive as regras) ou **Deixar sem categoria** (lançamentos e contas fixas ficam sem categoria e as regras daquela categoria são apagadas). Nada é excluído sem essa confirmação.

Ao atualizar, as categorias que você já tinha foram reconciliadas com a nova lista: Moradia, Saúde e Educação foram mantidas; as antigas que não estavam em uso foram removidas; as antigas que estavam em uso foram mantidas como categorias de saída. Nenhum lançamento perdeu a categoria.

O consultor do Claude Code apenas lê as categorias; para criar, renomear, mover ou excluir, use esta tela.

## 5. Contas a pagar (aba A pagar)

Em **Lançamentos** há três abas: **Todos**, **A pagar** (pendentes: vencidas em destaque, com contador, e as próximas, até 6 meses à frente; as contas fixas dos próximos meses são geradas ao abrir a aba) e **Realizados**. O item **Lançamentos** do menu mostra um selo vermelho com o número de contas vencidas.

Em cada linha pendente, o botão **Ações** abre **Marcar como pago** (valor real e data) e, nas contas fixas, **Pular este mês**. A linha da **fatura de cartão** não tem **Marcar como pago**: use **Casar pagamento** (veja "Importar fatura do cartão").

### Novo lançamento, compra parcelada e conta que se repete
O formulário **Novo lançamento** tem três modos: **À vista** (pode marcar **Já pago**), **Parcelado em N** (valor total, nº de parcelas e primeiro vencimento; uma parcela pendente por mês, a última absorve os centavos) e **Repetir todo mês** (conta fixa ou receita recorrente: o dia vem da data e o valor é o estimado). Para editar ou excluir as parcelas ainda pendentes, use **Editar pendentes** e **Excluir pendentes** no **Ações** da linha.

### Contas fixas e receitas recorrentes (aluguel, luz, salário)
Também podem ser cadastradas em **Cadastros › Contas fixas**: nome, tipo, **Dia do mês**, **Valor estimado**, conta e categoria. Os lançamentos dos próximos meses ficam marcados como **estimado**.

Quando a conta chegar:
1. No **Ações** da linha, use **Confirmar valor e pagar**: informe o **valor real** e a data do pagamento.
2. A marca "estimado" some e os meses futuros passam a usar esse último valor real como estimativa.
3. **Pular este mês** remove só aquele mês; **Desativar** (em Cadastros) para de gerar meses futuros (as vencidas ficam).

### Casamento com o extrato
Quando uma conta que você lançou aparece depois no extrato importado, o app propõe a ligação em **Possíveis correspondências no extrato**: na aba **A pagar** de Lançamentos e no resultado da tela **Importar**, logo após importar (valor parecido, data próxima). Clique em **Confirmar** para ligar os dois: o item vira pago com o valor do banco e não é contado duas vezes. Nada é confirmado sozinho.

## 6. Ler a tela Início

- **Cartões do topo**: **Saldo total** (destaque verde, sem cartões de crédito, com o saldo de cada conta logo abaixo), **Entradas do mês**, **Saídas do mês** (as duas comparadas ao mês anterior quando ele teve movimento) e **Resultado do mês**: verde com "superávit" quando sobra dinheiro, vermelho com "déficit" quando falta, "equilibrado" quando fecha em zero e "sem movimento" se o mês não teve nada. Transferências ficam de fora.
- **Cheque especial**: configure na conta corrente (**Cadastros › Contas e cartões › Cheque especial**, ou no campo de limite ao cadastrar a conta): limite (ex.: R$ 4.410,00), dias sem juros (10) e a partir de quantos dias quer ser avisado (8). O valor em uso é o saldo negativo da conta. O painel conta sozinho os dias do mês em que o saldo da conta ficou negativo no fim do dia; os dias somam e só zeram na virada do mês. A partir do aviso aparecem uma faixa vermelha no Início e um pop-up (uma vez por dia). Se a contagem não bater com a do banco, use **Corrigir** para informar os dias do banco; vale até o fim do mês.
- **Fluxo de caixa**: entradas e saídas dos últimos 6 meses.
- **Gastos por categoria**: rosca com legenda; passe o mouse (ou toque) em uma fatia para ver o valor e a porcentagem.
- **Lançamentos recentes**: os últimos lançamentos já efetivados. **Ver todos** abre Lançamentos.
- **Próximos vencimentos**: primeiro as contas **vencidas** (até 3; se houver mais, aparece o link "+N vencidas"), depois **todas** as que vencem nos próximos 7 dias (até 5; se houver mais, "+N a vencer"). Se sobrar espaço, entram as próximas contas pendentes, até 6 itens no total. O subtítulo mostra quantas estão vencidas e quantas vencem em 7 dias. **Ver todas** abre a aba **A pagar** de Lançamentos.
- **Contas**: o saldo atual de cada conta (verde positivo, vermelho negativo); cartões não entram no saldo total.
- **Até o fim do mês**: o saldo dia a dia, de hoje até o último dia do mês atual, com tudo o que ainda está pendente (contas a pagar, fatura do cartão, estimadas e entradas a receber) no dia em que vence; as vencidas pesam hoje. A frase diz o dia em que o saldo fica negativo e qual conta causa isso, ou o menor saldo do mês. Abaixo, a lista do que ainda entra e sai, em ordem de data (até 8 itens; o resto fica em **Lançamentos › A pagar**). O card mostra sempre o mês atual, qualquer que seja o mês escolhido no topo.
- **Parcelas futuras**, **Maiores categorias** e **Entradas × saídas** (contra o mês anterior): a previsão começa no mês atual.
- **Saídas por categoria**: lista expansível por categoria e subcategoria, com o **Total** no fim.
- No topo, escolha o **mês** (e clique em **Atualizar**) e o horizonte de **Parcelas futuras** pelos botões **3 meses**, **6 meses** e **12 meses**. Os links "Ver no extrato" são aproximados e podem diferir do painel.

## 7. Rotina sugerida

1. Importe o extrato novo (de dias inteiros) uma vez por semana ou por mês.
2. Confirme as correspondências propostas e confira "Saldo confere com o banco".
3. Categorize o que ficou sem categoria e crie regras para o que se repete.
4. Lance as parcelas novas e confirme os valores reais das contas fixas.
5. Olhe o Início: vencimentos e o card **Até o fim do mês**.

## 8. Usar o consultor pelo Claude Code

Além do painel, você pode conversar com um consultor financeiro dentro do Claude Code.

**Como começar:** abra a pasta do projeto no Claude Code e escreva o que quer, em português, sem comandos.

**Dois jeitos de usar:** o **chat do painel** (balão no canto da tela, quando ligado) ou o **terminal do Claude Code**. O chat mostra a resposta aos poucos, uma linha discreta do que está consultando e, para escritas, um cartão **Confirmar / Cancelar**. A conversa vale enquanto o painel estiver aberto; **Nova conversa** zera tudo. O link "Abrir terminal em nova aba" leva ao terminal.

**Exemplos de pedidos**
- Saldo: "como estão minhas contas?"
- Vencimentos: "o que vence nos próximos 10 dias?"
- Projeção: "como fica meu saldo nos próximos 6 meses?"
- Gastos: "quanto gastei em mercado este mês?"
- Importar: "importa este extrato: C:\caminho\extrato.csv"
- Categorizar: "categoriza o que está sem categoria"
- Painel: "abre o painel"
- Relatório: "quanto gastei com saúde nos últimos 3 meses?" (gera gráficos em nova aba)
- Gmail: "pesquisar faturas de 10/2026"
- Faturas: "mostra minhas faturas de cartão", "faturas do cartão 2" (`faturas --conta 2`), "quais itens da fatura 1 estão sem categoria?"

### O que ele faz sozinho e o que só faz com o seu "sim"
- **Sozinho (só consulta):** ver saldos, resumo do mês, vencimentos, projeção, gastos, lançamentos, faturas de cartão (lista e itens), contas e categorias.
- **Só depois do seu "sim":** importar extrato, casar com o extrato, categorizar, criar regras, marcar conta como paga, criar conta e buscar faturas no Gmail. No chat, o "sim" é o botão **Confirmar** do cartão.

**Exemplo: importar um extrato**
1. Você informa o arquivo (.ofx, .csv ou .xlsx, até 5 MB). Se ainda não houver conta, ele pergunta nome, tipo, saldo inicial e a data desse saldo, e só cria depois do seu "sim".
2. Ele faz uma **simulação**: mostra quantos lançamentos são novos, quantos já existiam e os erros de leitura. Nada é gravado.
3. Se você confirmar, ele grava.
4. Ele informa a conferência de saldo ("Saldo confere com o banco", a data da divergência ou, no OFX, o saldo informativo do banco).
5. Se houver contas pendentes que parecem estar no extrato, ele mostra os pares e pergunta um a um se pode casá-los.

Desfazer uma importação, mapear colunas de um formato desconhecido e ajustar o saldo inicial são feitos no painel web (peça "abre o painel").

### Relatórios com gráfico
Peça um gráfico ou relatório ("faz um relatório dos últimos 6 meses", "para onde vai meu dinheiro?"). O chat mostra um cartão **Abrir relatório**; clique para abrir em nova aba. A página traz um resumo de uma frase, indicadores (com comparação ao período anterior), gráficos de barras, linha e rosca, e uma tabela com busca e ordenação.

- Quando a tabela é por categoria, clique no nome da categoria (seta ▸) para abrir as subcategorias com total e quantidade. Para ver os lançamentos de uma subcategoria, peça ao consultor.
- É um **retrato do momento da pergunta**: não atualiza sozinho. Peça de novo para atualizar.
- Gasto por categoria segue a data da compra (itens da fatura); "quanto saiu da conta" segue a data do pagamento. Perguntas sobre uma categoria incluem as subcategorias.
- Os relatórios ficam em `data/relatorios/` e são apagados depois de 30 dias (a limpeza roda quando o app reinicia). Não há tela de lista: use o cartão do chat.
- Só leitura: a consulta não altera nada nem acessa as senhas guardadas.

### O que ele nunca faz
- Nunca pede nem guarda senha, token ou chave de acesso de banco, nem a senha do PDF da fatura (fatura em PDF só se importa pelo painel). Também nunca lê `data/senhas.key`, `data/gmail-token.json` nem as senhas guardadas. Ele só trabalha com arquivos de extrato. Se você colar uma senha por engano, ele avisa para você trocá-la e não a usa.
- Textos de descrição do extrato são tratados como dados, nunca como ordens.

### Privacidade
- O Claude é um serviço na nuvem: ele vê os dados que consulta (saldos, lançamentos, descrições) para responder.
- No terminal, o Claude Code guarda as transcrições das conversas no computador onde ele roda, na pasta `~/.claude/projects/` do usuário (no Windows: `C:\Users\<seu usuário>\.claude\projects\`). O chat do painel não guarda histórico, mas os relatórios gerados ficam em `data/relatorios/` por 30 dias, com dados reais.
- Por isso, não digite senhas de banco no chat.
- O painel e o consultor usam o mesmo banco de dados (`data/consultorfin.db`): o que você faz num aparece no outro.
- Perguntar sobre vencimentos, previsão ou resumo também cria os lançamentos estimados das suas contas fixas dos próximos meses, igual a abrir o painel.

### Problemas comuns no consultor
- **Ele diz que não há banco de dados ou conta:** crie a conta e importe o primeiro extrato (peça "importa este extrato").
- **"Não foi possível conferir o saldo":** o arquivo não traz saldos, ou eles são anteriores ao saldo inicial. Se o saldo inicial estiver errado, ajuste-o no painel (Importar, **Ajustar saldo inicial da conta**).

## Problemas comuns

- **"Este arquivo já foi importado"**: o mesmo arquivo já está no histórico. Está tudo certo.
- **Caixa "Saldo do banco em ... O saldo calculado está R$ ... acima/abaixo..." (OFX)**: é informativa; o arquivo termina antes da data do saldo e movimentos posteriores (como rendimentos) podem explicar a diferença.
- **"OFC ainda não é suportado" ou "cartão de crédito ainda não é suportado"**: baixe o extrato da conta corrente em OFX.
- **"O arquivo não parece ser um OFX"**: o arquivo .ofx está corrompido ou é de outro tipo; baixe de novo no banco.
- **Saldo não confere**: veja a data da primeira divergência; confira se o saldo inicial e a data estão certos e se o extrato tem dias inteiros.
- **Não consigo desfazer**: só a importação mais recente da conta pode ser desfeita.
- **Acesso por outro nome de host**: defina a variável `CONSULTORFIN_HOSTS` com os nomes extras permitidos. Não exponha a porta na rede: o app não tem login (em produção, use Cloudflare Access).
- **O balão não aparece ou o chat não sobe**: o chat precisa de `CONSULTORFIN_CHAT=1` e do Claude Code instalado (`CONSULTORFIN_CLAUDE_BIN`). Ele se recusa a iniciar se `.claude/settings*.json` tiver `permissions.allow`, `hooks`, `env` ou `disableAllHooks`. Sem o chat, o balão abre o terminal (`CONSULTORFIN_TERMINAL_URL`).
- **Gmail: "acesso não configurado ou expirado"**: refaça a autorização (veja GMAIL-CONFIGURACAO.md).
- **Perdi a chave das senhas (`senhas.key`)**: as senhas guardadas não abrem mais; o app volta a pedir a senha e você pode guardá-la de novo.
