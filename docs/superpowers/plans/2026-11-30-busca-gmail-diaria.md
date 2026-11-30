# Busca diária no Gmail — Plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A VPS busca faturas e notas da Clear no Gmail todo dia, mostra o resultado na tela Importar e o chat atende o pedido manual de primeira.

**Architecture:** `app/dominio/busca_diaria.py` guarda e interpreta o registro da última execução (tabela `configuracoes`). `app/busca_diaria.py` é o executável agendado, que chama `operacoes.gmail_buscar` e `operacoes.gmail_notas`. Um `systemd timer` o dispara; a tela Importar lê o registro.

**Tech Stack:** Python 3.11+, SQLite, FastAPI + Jinja2, pytest, systemd 255.

**Spec:** `docs/superpowers/specs/2026-11-30-busca-gmail-diaria-design.md`

## Global Constraints

- Gmail somente leitura; nenhuma IA na execução agendada.
- O registro guarda só contagens e mensagens fixas em português: nada de assunto, remetente, nome de arquivo ou texto de exceção inesperada.
- A rotina **não** entra em `app.consultor.cli` nem em `app/chat/guarda.py`.
- Janela: mês anterior e atual. Horário: 07:00 America/Sao_Paulo, `Persistent=true`. Atraso: mais de 36 horas.
- Repositório público: só dados inventados nos testes. Type hints nas funções públicas. Logs em logfmt (`event=...`).
- Interface em pt-BR, sem emojis, usando a macro `alerta` e o tema atual.
- Não tocar no container da porta 8000 da VPS.
- Testes: `.venv/Scripts/python -m pytest`.

## Review Focus

- Registro corrompido ou incompleto em `configuracoes`: a tela Importar abre normalmente, sem aviso.
- Instalação que nunca rodou a rotina (PC local): nenhum aviso, nem de atraso.
- Falha inesperada com texto sensível na exceção: só a mensagem genérica é gravada e impressa.
- Execução em janeiro: a janela começa em dezembro do ano anterior.
- Banco inexistente: sai com código 1 e não cria arquivo.

---

### Task 1: Registro da busca e executável

**Files:**
- Create: `app/dominio/busca_diaria.py`, `app/busca_diaria.py`
- Test: `tests/test_busca_diaria.py`

**Interfaces:**
- Consumes: `operacoes.gmail_buscar(con, hoje, mes, ate_mes) -> dict` e `operacoes.gmail_notas(...)` (chaves `novas`, `limite_atingido`; notas também `sem_senha`, `ilegiveis`; levantam `ErroLancamento` com mensagem segura); `cli.mensagem_inesperada(exc) -> str`; `repo.configuracoes.obter/definir`.
- Produces, em `app/dominio/busca_diaria.py`:
  - `CHAVE: str = "busca_gmail"`, `ATRASO: timedelta = timedelta(hours=36)`, `FUSO: timezone = timezone(timedelta(hours=-3))`
  - `@dataclass(frozen=True) ResultadoBusca(ok: bool, novas: int = 0, sem_senha: int = 0, ilegiveis: int = 0, limite_atingido: bool = False, erro: str | None = None)`
  - `@dataclass(frozen=True) AvisoBusca(quando: str, faturas_novas: int | None, notas_novas: int | None, problemas: tuple[str, ...])` (`None` quando aquela busca falhou)
  - `salvar(con: sqlite3.Connection, quando: datetime, faturas: ResultadoBusca, notas: ResultadoBusca) -> None` (`quando` com fuso; JSON `{"quando", "faturas", "notas"}`)
  - `aviso(con: sqlite3.Connection, agora: datetime) -> AvisoBusca | None` (`agora` com fuso)
- Produces, em `app/busca_diaria.py`: `executar(con: sqlite3.Connection, agora: datetime) -> tuple[ResultadoBusca, ResultadoBusca]` e `main(argv: list[str] | None = None) -> int` (opção `--db`; padrão `config.DB_PATH`).

Mensagens de `problemas`, nesta ordem (texto exato):

| Condição | Texto |
|---|---|
| faturas falhou | `Faturas: {erro}` |
| notas falhou | `Notas: {erro}` |
| `sem_senha > 0` | `{n} nota(s) não abriram: cadastre ou corrija a senha na tela Investimentos.` |
| `ilegiveis > 0` | `{n} nota(s) não foram lidas (layout não reconhecido).` |
| algum `limite_atingido` (uma vez) | `A busca atingiu o limite de 50 e-mails; as mensagens mais antigas podem ter ficado de fora.` |
| `agora - quando > ATRASO` | `A busca automática está atrasada: a última foi há mais de 36 horas.` |

- [ ] **Step 1: Escrever os testes que falham**

Reusar `Falso`, a fixture `db` e `HOSTIL` de `tests/test_consultor_gmail.py` (importar; `monkeypatch.setattr(operacoes, "_cliente_gmail", ...)`). `AGORA = datetime(2026, 10, 23, 7, 0, tzinfo=FUSO)`; `con` é o fixture em memória do `conftest.py`.

```python
OK = ResultadoBusca(ok=True)

def test_aviso_sem_registro(con):
    assert aviso(con, AGORA) is None

@pytest.mark.parametrize("bruto", ["", "x", "[]", "{}", '{"quando": "ontem"}',
    '{"quando": "2026-10-23T07:00:00-03:00", "faturas": 1, "notas": {}}'])
def test_registro_corrompido_e_ignorado(con, bruto):
    configuracoes.definir(con, CHAVE, bruto)
    assert aviso(con, AGORA) is None

def test_aviso_sucesso(con):
    salvar(con, AGORA, ResultadoBusca(ok=True, novas=2), ResultadoBusca(ok=True, novas=1))
    a = aviso(con, AGORA)
    assert (a.quando, a.faturas_novas, a.notas_novas, a.problemas) == ("23/10/2026 às 07:00", 2, 1, ())

def test_horario_em_utc_aparece_no_fuso_local(con):
    salvar(con, datetime(2026, 10, 23, 10, 0, tzinfo=timezone.utc), OK, OK)
    assert aviso(con, AGORA).quando == "23/10/2026 às 07:00"

def test_problemas_na_ordem(con):
    salvar(con, AGORA, ResultadoBusca(ok=False, erro="Falha X."),
           ResultadoBusca(ok=True, sem_senha=2, ilegiveis=1, limite_atingido=True))
    a = aviso(con, AGORA)
    assert a.faturas_novas is None and a.notas_novas == 0
    assert a.problemas == (
        "Faturas: Falha X.",
        "2 nota(s) não abriram: cadastre ou corrija a senha na tela Investimentos.",
        "1 nota(s) não foram lidas (layout não reconhecido).",
        "A busca atingiu o limite de 50 e-mails; as mensagens mais antigas podem ter ficado de fora.")

@pytest.mark.parametrize("horas, atrasada", [(36, False), (37, True)])
def test_atraso(con, horas, atrasada):
    salvar(con, AGORA, OK, OK)
    assert bool(aviso(con, AGORA + timedelta(hours=horas)).problemas) is atrasada

@pytest.mark.parametrize("agora, esperado", [
    (datetime(2027, 1, 5, 7, tzinfo=FUSO), ("2026-12", "2027-01")),
    (AGORA, ("2026-09", "2026-10"))])
def test_janela_mes_anterior_e_atual(con, monkeypatch, agora, esperado):
    vistos = []
    def falsa(con, hoje, mes, ate):
        vistos.append((mes, ate))
        return {"novas": 0, "limite_atingido": False, "sem_senha": 0, "ilegiveis": 0}
    monkeypatch.setattr(operacoes, "gmail_buscar", falsa)
    monkeypatch.setattr(operacoes, "gmail_notas", falsa)
    executar(con, agora)
    assert vistos == [esperado, esperado]

def test_falha_de_uma_nao_impede_a_outra(con, monkeypatch):
    def quebra(*_): raise RuntimeError(HOSTIL)
    monkeypatch.setattr(operacoes, "gmail_buscar", quebra)
    monkeypatch.setattr(operacoes, "gmail_notas",
                        lambda *_: {"novas": 3, "limite_atingido": False, "sem_senha": 0, "ilegiveis": 0})
    faturas, notas = executar(con, AGORA)
    assert not faturas.ok and faturas.erro == cli.MSG_INESPERADO
    assert notas.ok and notas.novas == 3
    assert HOSTIL not in configuracoes.obter(con, CHAVE)

def test_main_sucesso(db, capsys, monkeypatch):
    monkeypatch.setattr(operacoes, "_cliente_gmail", lambda: Falso())
    assert main(["--db", str(db)]) == 0
    assert HOSTIL not in "".join(capsys.readouterr())

def test_main_falha_de_acesso(db, monkeypatch):
    erro = ErroGmail("O Gmail ainda não foi configurado.")
    monkeypatch.setattr(operacoes, "_cliente_gmail", lambda: Falso(erro))
    assert main(["--db", str(db)]) == 1
    con = conectar(db)
    assert "Faturas: O Gmail ainda não foi configurado." in aviso(con, datetime.now(FUSO)).problemas
    con.close()

def test_main_sem_banco(tmp_path, capsys):
    assert main(["--db", str(tmp_path / "nao.db")]) == 1
    assert not (tmp_path / "nao.db").exists()
    assert "event=busca_diaria_falhou erro=SemBanco" in capsys.readouterr().err
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `.venv/Scripts/python -m pytest tests/test_busca_diaria.py -v`
Expected: FAIL (`ModuleNotFoundError: app.dominio.busca_diaria`)

- [ ] **Step 3: Implementar `salvar` e `aviso` em `app/dominio/busca_diaria.py`**

`aviso` devolve `None` para qualquer registro que não se converta nas dataclasses.

- [ ] **Step 4: Implementar `executar` e `main` em `app/busca_diaria.py`**

`hoje = agora.date()`; mês anterior com `somar_meses`. Cada busca isolada: `ErroLancamento` grava `str(exc)`; qualquer outra exceção faz `con.rollback()`, grava `mensagem_inesperada(exc)` e loga `event=busca_diaria_falhou etapa=... erro=<Tipo>`. `main`: confere o arquivo do banco, `conectar`, `migrar`, `executar` com `datetime.now(FUSO)`, imprime uma linha logfmt por etapa só com contagens; retorna 0 se as duas deram certo, senão 1. Terminar com `if __name__ == "__main__": sys.exit(main())`.

- [ ] **Step 5: Rodar e ver passar**

Run: `.venv/Scripts/python -m pytest tests/test_busca_diaria.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add app/busca_diaria.py app/dominio/busca_diaria.py tests/test_busca_diaria.py docs/superpowers
git commit -m "Gmail: rotina diária de busca de faturas e notas, com registro do resultado"
```

---

### Task 2: Aviso na tela Importar

**Files:**
- Modify: `app/web/rotas/importar.py` (`_pagina_inicial`), `app/web/templates/importar/index.html` (bloco `mensagens`)
- Test: `tests/test_web_busca_diaria.py`

**Interfaces:**
- Consumes: `busca_diaria.aviso(con, datetime.now(FUSO))`, `busca_diaria.salvar`, `ResultadoBusca`, `FUSO`.
- Produces: variável de template `busca: AvisoBusca | None`; elemento `id="busca-gmail"`.

Conteúdo, dentro de `<div id="busca-gmail">`, com `alerta("info")` sem problemas e `alerta()` (padrão, alerta) com problemas:
`Última busca no Gmail: {quando}. Faturas novas: {n}. Notas novas: {n}.` (omitir a contagem que for `None`), seguido de um parágrafo por problema.

- [ ] **Step 1: Escrever os testes que falham**

Fixtures `db` (via `criar_banco(tmp_path / "t.db", com_extrato=False)`) e `cliente` (`create_app(db)` + `TestClient`, como em `tests/test_web_fila.py`).

```python
def test_sem_registro_nao_mostra_aviso(cliente):
    r = cliente.get("/importar")
    assert r.status_code == 200 and 'id="busca-gmail"' not in r.text

def test_mostra_ultima_busca(cliente, db):
    _salvar(db, ResultadoBusca(ok=True, novas=2), ResultadoBusca(ok=True, novas=1))
    texto = cliente.get("/importar").text
    assert 'id="busca-gmail"' in texto and "alerta info" in texto
    assert "Faturas novas: 2." in texto and "Notas novas: 1." in texto

def test_falha_destacada_e_escapada(cliente, db):
    _salvar(db, ResultadoBusca(ok=False, erro="<b>x</b>"), ResultadoBusca(ok=True))
    texto = cliente.get("/importar").text
    assert "Faturas: &lt;b&gt;x&lt;/b&gt;" in texto and "Faturas novas" not in texto
```

`_salvar(db, f, n)` abre `conectar(db)`, chama `salvar(con, datetime.now(FUSO), f, n)` e fecha.

- [ ] **Step 2: Rodar e ver falhar**

Run: `.venv/Scripts/python -m pytest tests/test_web_busca_diaria.py -v`
Expected: os dois últimos FAIL

- [ ] **Step 3: Passar `busca` em `_pagina_inicial` e renderizar no template**

- [ ] **Step 4: Rodar e ver passar**

Run: `.venv/Scripts/python -m pytest tests/test_web_busca_diaria.py tests/test_web_importar.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/web tests/test_web_busca_diaria.py
git commit -m "Importar: mostra a última busca automática no Gmail e destaca falhas"
```

---

### Task 3: Chat entende o pedido de primeira

**Files:**
- Modify: `app/chat/prompt.py` (`NOTA_CHAT`), `CLAUDE.md` (seção "Como consultar")
- Test: `tests/test_chat_argv.py`

- [ ] **Step 1: Escrever o teste que falha**

```python
def test_prompt_explica_o_pedido_de_importar_do_gmail() -> None:
    texto = _prompt(montar_argv(sessao=None))
    for trecho in ("busca automática diária no Gmail", "`gmail-buscar`", "`gmail-notas`",
                   "dados da Clear", "o cartão Confirmar é a confirmação", "só entra pelo painel"):
        assert trecho in texto
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `.venv/Scripts/python -m pytest tests/test_chat_argv.py -k gmail -v`
Expected: FAIL

- [ ] **Step 3: Acrescentar a `NOTA_CHAT`, antes de "Nunca mencione comandos"**

```text
Há uma busca automática diária no Gmail (faturas e notas da Clear). Pedido de importar ou buscar faturas, notas ou "dados da Clear" significa buscar agora: chame direto `gmail-buscar` e `gmail-notas` (mês atual, ou o período pedido), os dois quando o pedido citar os dois, sem perguntar antes (o cartão Confirmar é a confirmação). Depois diga em uma frase o que só entra pelo painel (extrato e posição .xlsx da Clear e extratos de banco).
```

- [ ] **Step 4: Atualizar o `CLAUDE.md` (modo consultor)**

Incluir `gmail-notas` na lista de escritas e acrescentar o item: ``- Gmail: `gmail-buscar` traz faturas de cartão para a fila da tela Importar; `gmail-notas [--mes AAAA-MM]` importa as notas de negociação da Clear. Uma busca automática diária faz as duas.``

- [ ] **Step 5: Rodar e ver passar**

Run: `.venv/Scripts/python -m pytest tests/test_chat_argv.py tests/test_consultor_skills.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add app/chat/prompt.py CLAUDE.md tests/test_chat_argv.py
git commit -m "Chat: pedido de importar faturas e dados da Clear vai direto às buscas do Gmail"
```

---

### Task 4: Agendamento e documentação

**Files:**
- Create: `deploy/consultorfin-gmail.service`, `deploy/consultorfin-gmail.timer`
- Modify: `README.md` (seções "Faturas do Gmail" e "Produção (VPS)"), `docs/PASSO-A-PASSO.md` (seção "Faturas do Gmail")

- [ ] **Step 1: Criar `deploy/consultorfin-gmail.service`**

```ini
[Unit]
Description=ConsultorFin: busca diária no Gmail
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=ubuntu
WorkingDirectory=/home/ubuntu/consultorfin
ExecStart=/home/ubuntu/consultorfin/.venv/bin/python -m app.busca_diaria
NoNewPrivileges=true
PrivateTmp=true
MemoryMax=300M
TimeoutStartSec=600
```

- [ ] **Step 2: Criar `deploy/consultorfin-gmail.timer`**

```ini
[Unit]
Description=ConsultorFin: busca diária no Gmail às 07:00 (Brasília)

[Timer]
OnCalendar=*-*-* 07:00:00 America/Sao_Paulo
Persistent=true

[Install]
WantedBy=timers.target
```

- [ ] **Step 3: Documentar**

README, Produção: instalação (`sudo cp deploy/consultorfin-gmail.* /etc/systemd/system/`, `sudo systemctl daemon-reload`, `sudo systemctl enable --now consultorfin-gmail.timer`), teste (`sudo systemctl start consultorfin-gmail`) e log (`journalctl -u consultorfin-gmail`). Nas duas seções de Gmail: busca diária às 07:00 na VPS, mês anterior e atual, notas importadas sem confirmação, faturas na fila, aviso na tela Importar.

- [ ] **Step 4: Rodar a suíte inteira**

Run: `.venv/Scripts/python -m pytest -q`
Expected: tudo PASS

- [ ] **Step 5: Commit**

```bash
git add deploy README.md docs/PASSO-A-PASSO.md
git commit -m "Gmail: timer diário na VPS e documentação"
```

---

## Publicação (só com o "sim" do dono)

Depois da revisão: merge na `main`, `git push`, e na VPS `git pull`, restart do `consultorfin` e os comandos de instalação do README. Conferir com `systemctl list-timers consultorfin-gmail.timer`, uma execução manual e o aviso na tela Importar.
