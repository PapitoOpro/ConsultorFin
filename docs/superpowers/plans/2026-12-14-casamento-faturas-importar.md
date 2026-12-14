# Casamento fatura × pagamento na tela Importar — Plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Tornar o casamento fatura × pagamento do banco visível e operável na tela Importar.

**Architecture:** Regras e consultas novas em `app/dominio/faturas_pagamento.py` (SQL em `app/repo/`);
rotas finas em `app/web/rotas/importar.py` e um parcial Jinja + HTMX. A regra de casamento não muda.

**Tech Stack:** Python 3.11, FastAPI, Jinja2, HTMX, SQLite, pytest.

**Spec:** `docs/superpowers/specs/2026-12-14-casamento-faturas-importar-design.md`

## Global Constraints

- Regra de casamento inalterada: valor exato, vencimento ± `JANELA_DIAS` (7), parcial só manual.
- Pagamentos sem fatura: só os dos últimos 90 dias (`DIAS_PAGAMENTO_SEM_FATURA = 90`).
- Fatura entra no bloco só se `data_vencimento <= hoje + JANELA_DIAS`.
- Bloco só aparece quando há pendência; botões de Lançamentos permanecem.
- Textos em pt-BR, datas DD/MM/AAAA, valores via filtro `brl`; descrições do banco sempre escapadas (autoescape Jinja; nunca `|safe`).
- Cores só das variáveis de `tema.css`; ícones via `icone()`; sem emoji.
- Falha ao montar o bloco não derruba a tela Importar (log `event=pendencias_faturas_falhou`, bloco omitido).
- Logs logfmt sem valores financeiros. Testes só com dados inventados (repositório público).
- `pytest` inteiro passa ao fim de cada task.

## Review Focus

1. Fatura com dois pagamentos compatíveis: casar um deve trocar o bloco da fatura inteiro (não deixar o segundo botão ativo). → teste na Task 3.
2. Clique duplo / fatura já paga por outra aba: rota devolve o erro na própria linha, status 200. → teste na Task 3.
3. `fatura_importada` inválido ou inexistente na URL: página abre normal, sem aviso. → teste na Task 5.
4. Pagamento `tipo='saida'` (não classificado) não aparece em "sem fatura" — só `pagamento_fatura`; mas continua proposto sob a fatura. → teste na Task 2.
5. Desfazer um casamento automático e importar outro extrato recasa a mesma dupla (comportamento já existente, fora do escopo; não corrigir, só não piorar).

---

### Task 1: `casar_automaticamente` devolve as faturas casadas

**Files:**
- Modify: `app/dominio/faturas_pagamento.py` (`casar_automaticamente`)
- Modify: `app/importacao/servico.py` (`ResumoImportacao`, fim de `importar`)
- Modify: `tests/test_fatura_pagamento.py` (asserts `== 0/1` → listas)
- Test: `tests/test_fatura_pagamento.py`, `tests/test_importacao.py`

**Interfaces:**
- Produces: `casar_automaticamente(con: Any) -> list[int]` (ids das faturas casadas, ordem de vencimento);
  `ResumoImportacao.faturas_casadas: list[int] = field(default_factory=list)`.

- [ ] **Step 1: Ajustar/escrever testes**

```python
# test_fatura_pagamento.py
assert pag.casar_automaticamente(con) == []          # ambíguo
assert pag.casar_automaticamente(con) == [fid]       # candidata única
assert pag.casar_automaticamente(con) == []          # idempotente

# test_importacao.py (novo): extrato com o pagamento exato da fatura importada antes
def test_importar_extrato_informa_faturas_casadas(con) -> None:
    ...  # fatura venc. 2026-10-10 total R$ 300,00; extrato com "PAGAMENTO DE FATURA" -300,00 em 2026-10-09
    assert resumo.faturas_casadas == [fid]
```

- [ ] **Step 2:** `.venv/Scripts/python -m pytest tests/test_fatura_pagamento.py tests/test_importacao.py -q` → FAIL.
- [ ] **Step 3:** Implementar: acumular `int(fat["id"])` em lista; `importar` guarda o retorno em `faturas_casadas`. `importar_fatura` só ignora o retorno.
- [ ] **Step 4:** Mesmo comando → PASS; depois `pytest -q` inteiro → PASS.
- [ ] **Step 5:** Commit `Casamento automático informa quais faturas casou`.

---

### Task 2: Pendências e detalhes para a tela (domínio + repo)

**Files:**
- Modify: `app/repo/faturas.py` — `a_pagar_ate(con, venc_max: str) -> list[Row]` (a pagar com `lancamento_id`, `data_vencimento <= venc_max`, JOIN `contas` trazendo `conta_nome`, ordem vencimento, id)
- Modify: `app/repo/lancamentos.py` — `pagamentos_fatura_sem_casamento(con, data_min: str) -> list[Row]` (`tipo='pagamento_fatura'`, compensado, conta não-cartão, `data >= data_min`, sem fatura com `pagamento_lancamento_id = l.id`, ordem data, id)
- Modify: `app/dominio/faturas_pagamento.py`
- Test: `tests/test_fatura_pagamento.py`

**Interfaces:**
- Produces (em `faturas_pagamento.py`):

```python
DIAS_PAGAMENTO_SEM_FATURA = 90

@dataclass(frozen=True)
class FaturaPendente:
    fatura_id: int; conta_nome: str; data_vencimento: str; total_centavos: int
    propostas: list[PropostaPagamento]

@dataclass(frozen=True)
class PagamentoSemFatura:
    lancamento_id: int; data: str; descricao: str; valor_centavos: int

@dataclass(frozen=True)
class Pendencias:
    faturas: list[FaturaPendente]; pagamentos: list[PagamentoSemFatura]
    @property
    def vazio(self) -> bool: ...

@dataclass(frozen=True)
class FaturaCasada:
    fatura_id: int; conta_nome: str; data_vencimento: str
    pagamento_data: str; valor_centavos: int  # valor da linha do banco (negativo)

def pendencias(con: Any, hoje: date) -> Pendencias: ...
def detalhar_casadas(con: Any, fatura_ids: list[int]) -> list[FaturaCasada]: ...
def situacao_pagamento(con: Any, fatura_id: int) -> Literal["casado", "escolher", "aguardando"]: ...
```

Regras: `pendencias` usa `a_pagar_ate(hoje + JANELA_DIAS)` e `propor_pagamentos` (com parciais);
`pagamentos` = `pagamentos_fatura_sem_casamento(hoje − 90 dias)` menos os ids já propostos em alguma fatura.
`detalhar_casadas` ignora ids sem pagamento casado. `situacao_pagamento`: pago → `casado`;
`propor_pagamentos` não vazio → `escolher`; senão `aguardando`; fatura inexistente → `FaturaNaoEncontrada`.

- [ ] **Step 1: Testes** (reusar `_setup`/`_pagto`/`HOJE`; fatura venc. 2026-10-10, total 30000):

```python
def test_pendencias_lista_fatura_com_propostas(con):
    cc, _, fid = _setup(con); lid = _pagto(con, cc, "2026-10-09"); _pagto(con, cc, "2026-10-11")
    p = pag.pendencias(con, HOJE)
    assert [f.fatura_id for f in p.faturas] == [fid]
    assert len(p.faturas[0].propostas) == 2 and p.faturas[0].conta_nome == "Cartao Teste"
    assert p.pagamentos == []                      # já propostos sob a fatura

def test_pendencias_omite_fatura_que_vence_depois_da_janela(con):
    _setup(con); assert pag.pendencias(con, date(2026, 10, 2)).faturas == []   # 10/10 > 02/10 + 7
    assert len(pag.pendencias(con, date(2026, 10, 3)).faturas) == 1

def test_pendencias_pagamento_sem_fatura_ate_90_dias(con):
    cc, _, _ = _setup(con)
    recente = _pagto(con, cc, "2026-08-01", valor=-12345)
    _pagto(con, cc, "2026-07-28", valor=-12345)    # HOJE − 91 dias: fora
    _pagto(con, cc, "2026-08-02", valor=-12345, tipo="saida")  # saída comum: fora
    assert [x.lancamento_id for x in pag.pendencias(con, HOJE).pagamentos] == [recente]

def test_pendencias_vazio_quando_tudo_casado(con):
    cc, _, fid = _setup(con); pag.confirmar_pagamento(con, fid, _pagto(con, cc, "2026-10-09"))
    assert pag.pendencias(con, HOJE).vazio

def test_detalhar_casadas_e_situacao(con):
    cc, _, fid = _setup(con)
    assert pag.situacao_pagamento(con, fid) == "aguardando"
    lid = _pagto(con, cc, "2026-10-09")
    assert pag.situacao_pagamento(con, fid) == "escolher"
    pag.confirmar_pagamento(con, fid, lid)
    assert pag.situacao_pagamento(con, fid) == "casado"
    [c] = pag.detalhar_casadas(con, [fid])
    assert (c.pagamento_data, c.valor_centavos) == ("2026-10-09", -30000)
```

- [ ] **Step 2:** `pytest tests/test_fatura_pagamento.py -q` → FAIL (atributos inexistentes).
- [ ] **Step 3:** Implementar repo + domínio conforme Interfaces.
- [ ] **Step 4:** `pytest -q` → PASS.
- [ ] **Step 5:** Commit `Pendências de pagamento de fatura para a tela Importar`.

---

### Task 3: Bloco "Faturas e pagamentos" na tela Importar

**Files:**
- Create: `app/web/templates/importar/_faturas_pagamentos.html`
- Modify: `app/web/templates/importar/index.html` (incluir o parcial logo após o card de envio de fatura PDF, antes de `#faturas-importadas`)
- Modify: `app/web/templates/importar/_casamento_resultado.html` (variável opcional `mensagem`, padrão "Casamento confirmado.")
- Modify: `app/web/rotas/importar.py` (`_pagina_inicial` + 2 rotas)
- Modify: `app/web/static/css/*.css` só se faltar estilo (reusar `.proposta`, `.selo`, `.campo-ajuda`)
- Test: `tests/test_importar_faturas_pagamentos.py` (fixtures `db_web`/`cliente` no padrão de `tests/test_fatura_integracao.py`, `hoje_fn = lambda: date(2026, 10, 27)`)

**Interfaces:**
- Consumes: `pendencias`, `confirmar_pagamento`, `desfazer_pagamento`, `PagamentoInvalido` (Task 2 / existentes).
- Produces: rotas
  - `POST /importar/fatura-pagamento/confirmar` (form `fatura_id`, `lancamento_id`) → `_casamento_resultado.html` com `mensagem="Pagamento casado: fatura paga."`; `PagamentoInvalido`/`ValueError` → `erro=str(exc)`, status 200; exceção inesperada → erro genérico "Não foi possível casar o pagamento. Nada foi alterado.", 500. Log `event=fatura_pagamento_casado origem=importar`.
  - `POST /importar/fatura-pagamento/desfazer` (form `fatura_id`) → idem, `mensagem="Pagamento desfeito: a fatura voltou a pendente."`.
  - contexto `pendencias: Pendencias | None` em `_pagina_inicial` (try/except → `None` + log).

Layout do parcial (`<section class="painel" id="faturas-pagamentos">`, só se `pendencias and not pendencias.vazio`):
- título "Faturas e pagamentos", subtítulo "Case o pagamento do banco com a fatura do cartão. Sem casar, o pagamento conta como despesa."
- por fatura: `<div class="proposta fatura-pendente">` com "Fatura {conta} · venc. {data} · {total}"; abaixo cada proposta (data, descrição, valor, selo "parcial" se `parcial`) com form HTMX `hx-target="closest .fatura-pendente"` `hx-swap="outerHTML"` e botão **Casar**; sem proposta: "Nenhum pagamento no extrato ainda." Texto de parcial igual ao de `faturas/_casamento.html`.
- pagamentos sem fatura: data, descrição, valor + "Sem fatura importada: conta como despesa." e link `#fatura-pdf` (âncora do card de envio de fatura; criar o `id` se não existir) "Enviar a fatura".

- [ ] **Step 1: Testes web**

```python
def test_importar_mostra_bloco_com_proposta(cliente, db_web):   # fatura + pagamento 09/10
    r = cliente.get("/importar"); assert 'id="faturas-pagamentos"' in r.text and "Casar" in r.text

def test_importar_sem_pendencia_nao_mostra_bloco(cliente_sem_fatura):
    assert 'id="faturas-pagamentos"' not in cliente_sem_fatura.get("/importar").text

def test_casar_pela_importar_marca_fatura_paga(cliente, db_web):
    r = cliente.post("/importar/fatura-pagamento/confirmar", data={"fatura_id": fid, "lancamento_id": lid})
    assert r.status_code == 200 and "Pagamento casado" in r.text
    # banco: faturas.pagamento_lancamento_id == lid

def test_casar_duas_vezes_mostra_erro_na_linha(cliente, db_web):
    ...  # segundo POST → 200 e "já está paga"

def test_desfazer_pela_importar(cliente, db_web):
    ...  # após casar, POST desfazer → "voltou a pendente"; pagamento_lancamento_id is None

def test_descricao_do_banco_escapada(cliente, db_web):
    ...  # pagamento com descrição "<b>X</b>" → "&lt;b&gt;" no HTML

def test_falha_nas_pendencias_nao_derruba_importar(cliente, monkeypatch):
    monkeypatch.setattr("app.web.rotas.importar.pendencias", boom); assert cliente.get("/importar").status_code == 200
```

- [ ] **Step 2:** `pytest tests/test_importar_faturas_pagamentos.py -q` → FAIL.
- [ ] **Step 3:** Implementar rotas, contexto e parcial.
- [ ] **Step 4:** `pytest -q` → PASS. Abrir `/importar` localmente (`iniciar.bat`) e conferir visual no tema escuro e em largura de celular.
- [ ] **Step 5:** Commit `Importar: bloco Faturas e pagamentos para casar pagamento com fatura`.

---

### Task 4: Resultado da importação de extrato mostra os casamentos

**Files:**
- Modify: `app/web/rotas/importar.py` (rota de confirmação do extrato: dentro do `try` de conferência)
- Modify: `app/web/templates/importar/resultado.html`
- Test: `tests/test_importar_faturas_pagamentos.py`

**Interfaces:**
- Consumes: `ResumoImportacao.faturas_casadas` (Task 1), `detalhar_casadas`, `pendencias` (Task 2), rota desfazer (Task 3).
- Produces: contexto `casadas: list[FaturaCasada]`, `n_pendencias: int` (faturas + pagamentos).

Seção `<section class="painel" aria-label="Faturas">` após "Conciliação de saldo", só se `casadas or n_pendencias`:
- cada casada: "Fatura {conta} · venc. {data} casada com o pagamento de {data} · {valor}" + form HTMX desfazer (`hx-target="closest .proposta"`).
- se `n_pendencias`: alerta "{n} pendência(s) de fatura precisam de você." + link `/importar#faturas-pagamentos` "Ver Faturas e pagamentos".

- [ ] **Step 1: Teste** `test_resultado_extrato_lista_fatura_casada`: com fatura importada (fixture), POST do fluxo de importação de um CSV/OFX inventado contendo o pagamento exato → HTML contém "casada com o pagamento" e "Desfazer". `test_resultado_extrato_aponta_pendencias`: dois pagamentos compatíveis → contém "precisam de você".
- [ ] **Step 2:** rodar → FAIL. **Step 3:** implementar. **Step 4:** `pytest -q` → PASS.
- [ ] **Step 5:** Commit `Importar: resultado do extrato mostra faturas casadas e pendências`.

---

### Task 5: Importar fatura em PDF volta para Importar com a situação do pagamento

**Files:**
- Modify: `app/web/rotas/faturas.py` (`confirmar`: redirect para `/importar?fatura_importada={resumo.fatura_id}#faturas-pagamentos`)
- Modify: `app/web/rotas/importar.py` (`pagina` aceita `fatura_importada: str = ""`; `_pagina_inicial` ganha `fatura_importada: dict[str, str] | None`)
- Modify: `app/web/templates/importar/index.html` (bloco `mensagens`)
- Test: `tests/test_importar_faturas_pagamentos.py`; ajustar testes existentes que esperam redirect para `/lancamentos` após confirmar fatura (`grep -rn "faturas/confirmar" tests`).

**Interfaces:**
- Consumes: `situacao_pagamento` (Task 2); `_destino(conta_id, vencimento)` de `app/web/rotas/faturas.py` (mover para `app/web/rotas/_util.py` ou importar localmente se der ciclo).

Textos exatos (alerta "sucesso", com link "Ver lançamentos da fatura" para `_destino(...)`):
- `casado`: "Fatura importada e casada automaticamente com o pagamento do banco."
- `escolher`: "Fatura importada. Escolha o pagamento do banco em Faturas e pagamentos, abaixo."
- `aguardando`: "Fatura importada. O pagamento ainda não está no extrato: importe o extrato depois de pagar."

`fatura_importada` inválido (`interpretar_id` falha) ou fatura inexistente → sem aviso, página normal.

- [ ] **Step 1: Testes** `test_get_importar_com_fatura_importada_mostra_situacao` (3 casos parametrizados), `test_fatura_importada_invalida_ignora` (`?fatura_importada=abc` e `=999999` → 200, sem "Fatura importada"), `test_confirmar_fatura_redireciona_para_importar` (Location começa com `/importar?fatura_importada=`).
- [ ] **Step 2:** rodar → FAIL. **Step 3:** implementar. **Step 4:** `pytest -q` → PASS.
- [ ] **Step 5:** Commit `Fatura em PDF: após importar, volta para Importar com a situação do pagamento`.

---

### Task 6: Documentação

**Files:**
- Modify: `docs/PASSO-A-PASSO.md:71` — casar pelo bloco **Faturas e pagamentos** da tela Importar (Lançamentos continua como atalho); descrever resumo pós-importação e o retorno após importar fatura.
- Modify: `CLAUDE.md` (modo consultor, linha de faturas) — "ela fica paga casando o pagamento do banco no painel (Importar → Faturas e pagamentos, ou Lançamentos)".
- Modify: `.claude/skills/*` e `README.md` só se citarem "Casar pagamento" em Lançamentos (`grep -rn "Casar pagamento\|casando o pagamento" .claude README.md docs`).

- [ ] **Step 1:** Editar. **Step 2:** `pytest -q` (inclui `test_consultor_skills.py`) → PASS.
- [ ] **Step 3:** Commit `Docs: casamento de fatura pela tela Importar`.
