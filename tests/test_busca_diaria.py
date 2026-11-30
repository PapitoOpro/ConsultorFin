"""Rotina diária de busca no Gmail e o registro do resultado (dados inventados)."""
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from app.busca_diaria import executar, main
from app.consultor import cli, operacoes
from app.db import conectar
from app.dominio.busca_diaria import CHAVE, FUSO, ResultadoBusca, aviso, salvar
from app.gmail.cliente import ErroGmail
from app.repo import configuracoes
from tests.test_consultor_gmail import HOSTIL, Falso, db  # noqa: F401 - fixture reaproveitada

AGORA = datetime(2026, 10, 23, 7, 0, tzinfo=FUSO)
OK = ResultadoBusca(ok=True)
SEM_NOVIDADE = {"novas": 0, "limite_atingido": False, "sem_senha": 0, "ilegiveis": 0}


def test_aviso_sem_registro(con) -> None:
    assert aviso(con, AGORA) is None


@pytest.mark.parametrize("bruto", [
    "", "x", "[]", "{}", '{"quando": "ontem"}',
    '{"quando": "2026-10-23T07:00:00-03:00", "faturas": 1, "notas": {}}',
    '{"quando": "2026-10-23T07:00:00", "faturas": {"ok": true}, "notas": {"ok": true}}',
])
def test_registro_corrompido_e_ignorado(con, bruto: str) -> None:
    configuracoes.definir(con, CHAVE, bruto)
    assert aviso(con, AGORA) is None


def test_aviso_sucesso(con) -> None:
    salvar(con, AGORA, ResultadoBusca(ok=True, novas=2), ResultadoBusca(ok=True, novas=1))
    a = aviso(con, AGORA)
    assert (a.quando, a.faturas_novas, a.notas_novas, a.problemas) == ("23/10/2026 às 07:00", 2, 1, ())


def test_horario_em_utc_aparece_no_fuso_local(con) -> None:
    salvar(con, datetime(2026, 10, 23, 10, 0, tzinfo=timezone.utc), OK, OK)
    assert aviso(con, AGORA).quando == "23/10/2026 às 07:00"


def test_problemas_na_ordem(con) -> None:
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
def test_atraso(con, horas: int, atrasada: bool) -> None:
    salvar(con, AGORA, OK, OK)
    esperado = ("A busca automática está atrasada: a última foi há mais de 36 horas.",) if atrasada else ()
    assert aviso(con, AGORA + timedelta(hours=horas)).problemas == esperado


@pytest.mark.parametrize("agora, esperado", [
    (datetime(2027, 1, 5, 7, tzinfo=FUSO), ("2026-12", "2027-01")),
    (AGORA, ("2026-09", "2026-10")),
])
def test_janela_mes_anterior_e_atual(con, monkeypatch, agora: datetime, esperado: tuple[str, str]) -> None:
    vistos: list[tuple[str, str]] = []

    def falsa(con: Any, hoje: Any, mes: str, ate: str) -> dict[str, Any]:
        vistos.append((mes, ate))
        return SEM_NOVIDADE

    monkeypatch.setattr(operacoes, "gmail_buscar", falsa)
    monkeypatch.setattr(operacoes, "gmail_notas", falsa)
    executar(con, agora)
    assert vistos == [esperado, esperado]


def test_falha_de_uma_nao_impede_a_outra(con, monkeypatch) -> None:
    def quebra(*_: Any) -> dict[str, Any]:
        raise RuntimeError(HOSTIL)

    monkeypatch.setattr(operacoes, "gmail_buscar", quebra)
    monkeypatch.setattr(operacoes, "gmail_notas", lambda *_: {**SEM_NOVIDADE, "novas": 3})
    faturas, notas = executar(con, AGORA)
    assert not faturas.ok and faturas.erro == cli.MSG_INESPERADO
    assert notas.ok and notas.novas == 3
    assert HOSTIL not in configuracoes.obter(con, CHAVE)


def test_main_sucesso(db, capsys, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(operacoes, "_cliente_gmail", lambda: Falso())
    assert main(["--db", str(db)]) == 0
    saida = "".join(capsys.readouterr())
    assert "event=busca_diaria etapa=faturas ok=True" in saida and HOSTIL not in saida


def test_main_falha_de_acesso(db, monkeypatch) -> None:  # noqa: F811
    erro = ErroGmail("O Gmail ainda não foi configurado.")
    monkeypatch.setattr(operacoes, "_cliente_gmail", lambda: Falso(erro))
    assert main(["--db", str(db)]) == 1
    con = conectar(db)
    try:
        assert "Faturas: O Gmail ainda não foi configurado." in aviso(con, datetime.now(FUSO)).problemas
    finally:
        con.close()


def test_main_sem_banco(tmp_path, capsys) -> None:
    assert main(["--db", str(tmp_path / "nao.db")]) == 1
    assert not (tmp_path / "nao.db").exists()
    assert "event=busca_diaria_falhou erro=SemBanco" in capsys.readouterr().err


_QUANDO = '"quando": "2026-10-23T07:00:00-03:00"'
_OK = '{"ok": true}'


@pytest.mark.parametrize("bruto", [
    '{"quando": "0001-01-01T00:00:00+00:00", "faturas": {"ok": true}, "notas": {"ok": true}}',
    '{"quando": "9999-12-31T23:59:00-05:00", "faturas": {"ok": true}, "notas": {"ok": true}}',
    "[" * 100_000 + "]" * 100_000,
    f'{{{_QUANDO}, "faturas": {{"ok": 0}}, "notas": {_OK}}}',
    f'{{{_QUANDO}, "faturas": {{"ok": "false"}}, "notas": {_OK}}}',
    f'{{{_QUANDO}, "faturas": {{"ok": false}}, "notas": {_OK}}}',
    f'{{{_QUANDO}, "faturas": {{"ok": true, "novas": "x"}}, "notas": {_OK}}}',
    f'{{{_QUANDO}, "faturas": {_OK}, "notas": {{"ok": true, "sem_senha": 1e400}}}}',
    f'{{{_QUANDO}, "faturas": {_OK}, "notas": {{"ok": true, "ilegiveis": -1}}}}',
    f'{{{_QUANDO}, "faturas": {_OK}, "notas": {{"ok": true, "limite_atingido": "nao"}}}}',
], ids=["ano-1", "ano-9999", "aninhado", "ok-int", "ok-texto", "falha-sem-erro", "novas-texto",
        "infinito", "negativo", "limite-texto"])
def test_registro_com_valores_invalidos_e_ignorado(con, bruto: str) -> None:
    configuracoes.definir(con, CHAVE, bruto)
    assert aviso(con, AGORA) is None
