"""Tela Importar: casamento fatura × pagamento do banco (dados inventados)."""
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import conectar, migrar
from app.main import create_app
from tests.test_fatura_pagamento import HOJE, _pagto, _setup


def _db(tmp_path: Path, montar) -> tuple[Path, dict[str, int]]:  # type: ignore[no-untyped-def]
    caminho = tmp_path / "t.db"
    c = conectar(caminho)
    try:
        migrar(c)
        ids = montar(c)
        c.commit()
    finally:
        c.close()
    return caminho, ids


def _cliente(caminho: Path) -> Iterator[TestClient]:
    app = create_app(caminho)
    app.state.hoje_fn = lambda: HOJE
    with TestClient(app) as c:
        yield c


def _com_dois_pagamentos(c: sqlite3.Connection) -> dict[str, int]:
    cc, _, fid = _setup(c)
    return {"fid": fid, "l1": _pagto(c, cc, "2026-10-09"), "l2": _pagto(c, cc, "2026-10-11")}


@pytest.fixture
def db_web(tmp_path: Path) -> tuple[Path, dict[str, int]]:
    return _db(tmp_path, _com_dois_pagamentos)


@pytest.fixture
def cliente(db_web: tuple[Path, dict[str, int]]) -> Iterator[TestClient]:
    yield from _cliente(db_web[0])


def _pago(caminho: Path, fid: int) -> int | None:
    c = conectar(caminho)
    try:
        return c.execute("SELECT pagamento_lancamento_id FROM faturas WHERE id = ?",
                         (fid,)).fetchone()[0]
    finally:
        c.close()


def test_importar_mostra_bloco_com_proposta(cliente: TestClient) -> None:
    r = cliente.get("/importar")
    assert r.status_code == 200
    assert 'id="faturas-pagamentos"' in r.text
    assert "Fatura Cartao Teste" in r.text and "Casar" in r.text


def test_importar_sem_pendencia_nao_mostra_bloco(tmp_path: Path) -> None:
    caminho, _ = _db(tmp_path, lambda c: {})
    for cli in _cliente(caminho):
        assert 'id="faturas-pagamentos"' not in cli.get("/importar").text


def test_casar_pela_importar_marca_fatura_paga(cliente: TestClient,
                                               db_web: tuple[Path, dict[str, int]]) -> None:
    caminho, ids = db_web
    r = cliente.post("/importar/fatura-pagamento/confirmar",
                     data={"fatura_id": ids["fid"], "lancamento_id": ids["l1"]})
    assert r.status_code == 200 and "Pagamento casado" in r.text
    assert _pago(caminho, ids["fid"]) == ids["l1"]


def test_casar_troca_o_bloco_inteiro_da_fatura(cliente: TestClient) -> None:
    html = cliente.get("/importar").text
    assert html.count('hx-target="#faturas-pagamentos"') == 2  # um botão por proposta
    assert html.count('name="retorno" value="bloco"') == 2


def test_casar_duas_vezes_mostra_erro_na_linha(cliente: TestClient,
                                               db_web: tuple[Path, dict[str, int]]) -> None:
    _, ids = db_web
    cliente.post("/importar/fatura-pagamento/confirmar",
                 data={"fatura_id": ids["fid"], "lancamento_id": ids["l1"]})
    r = cliente.post("/importar/fatura-pagamento/confirmar",
                     data={"fatura_id": ids["fid"], "lancamento_id": ids["l2"]})
    assert r.status_code == 200 and "já está paga" in r.text


def test_casar_com_id_invalido_mostra_erro(cliente: TestClient) -> None:
    r = cliente.post("/importar/fatura-pagamento/confirmar",
                     data={"fatura_id": "abc", "lancamento_id": "1"})
    assert r.status_code == 200 and "alerta erro" in r.text


def test_desfazer_pela_importar(cliente: TestClient,
                                db_web: tuple[Path, dict[str, int]]) -> None:
    caminho, ids = db_web
    cliente.post("/importar/fatura-pagamento/confirmar",
                 data={"fatura_id": ids["fid"], "lancamento_id": ids["l1"]})
    r = cliente.post("/importar/fatura-pagamento/desfazer", data={"fatura_id": ids["fid"]})
    assert r.status_code == 200 and "voltou a pendente" in r.text
    assert _pago(caminho, ids["fid"]) is None


def test_pagamento_sem_fatura_aparece_escapado(tmp_path: Path) -> None:
    def montar(c: sqlite3.Connection) -> dict[str, int]:
        cc, _, _ = _setup(c)
        lid = _pagto(c, cc, "2026-08-01", valor=-12345)
        c.execute("UPDATE lancamentos SET descricao = '<b>FATURA X</b>' WHERE id = ?", (lid,))
        return {}
    caminho, _ = _db(tmp_path, montar)
    for cli in _cliente(caminho):
        html = cli.get("/importar").text
        assert "&lt;b&gt;FATURA X&lt;/b&gt;" in html and "<b>FATURA X</b>" not in html
        assert "Nenhuma fatura a pagar combina com este pagamento" in html
        assert "Sem fatura importada" not in html


def test_falha_nas_pendencias_nao_derruba_importar(cliente: TestClient,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: object) -> None:
        raise RuntimeError("x")
    monkeypatch.setattr("app.web.rotas.importar.pendencias", boom)
    r = cliente.get("/importar")
    assert r.status_code == 200 and 'id="faturas-pagamentos"' not in r.text


MAPA = {"mapa_data": "Dia", "mapa_descricao": "Histórico", "mapa_valor": "Quanto"}


def _importar_csv(cli: TestClient, conta: int, linhas: str) -> str:
    csv = ("Dia;Histórico;Quanto\n" + linhas).encode("utf-8")
    r = cli.post("/importar/previa", files={"arquivo": ("e.csv", csv)},
                 data={"conta_id": str(conta), **MAPA})
    m = re.search(r'name="token" value="([^"]+)"', r.text)
    assert m, r.text
    r = cli.post("/importar/confirmar", data={"token": m.group(1), "conta_id": str(conta), **MAPA})
    assert r.status_code == 200
    return r.text


def _so_fatura(c: sqlite3.Connection) -> dict[str, int]:
    cc, _, fid = _setup(c)
    return {"cc": cc, "fid": fid}


def test_resultado_extrato_lista_fatura_casada(tmp_path: Path) -> None:
    caminho, ids = _db(tmp_path, _so_fatura)
    for cli in _cliente(caminho):
        html = _importar_csv(cli, ids["cc"], "09/10/2026;PAGAMENTO DE FATURA;-300,00\n")
        assert "casada com o pagamento de 09/10/2026" in html
        assert 'action="/importar/fatura-pagamento/desfazer"' in html
    assert _pago(caminho, ids["fid"]) is not None


def test_resultado_extrato_aponta_pendencias(tmp_path: Path) -> None:
    caminho, ids = _db(tmp_path, _so_fatura)
    for cli in _cliente(caminho):
        html = _importar_csv(cli, ids["cc"], "09/10/2026;PAGAMENTO DE FATURA;-300,00\n"
                                             "11/10/2026;PAGAMENTO DE FATURA;-300,00\n")
        assert "precisa de você" in html and 'href="/importar#faturas-pagamentos"' in html
        assert "casada com o pagamento" not in html


def test_resultado_extrato_sem_fatura_nao_mostra_secao(tmp_path: Path) -> None:
    from app.repo.contas import criar_conta
    caminho, ids = _db(tmp_path, lambda c: {"cc": criar_conta(c, "Corrente Teste", "corrente")})
    for cli in _cliente(caminho):
        html = _importar_csv(cli, ids["cc"], "20/10/2026;PIX INVENTADO;-12,00\n")
        assert 'aria-label="Faturas"' not in html


def _fatura_com(c: sqlite3.Connection, pagamentos: int, casar: bool) -> dict[str, int]:
    from app.dominio import faturas_pagamento as pag
    cc, _, fid = _setup(c)
    lids = [_pagto(c, cc, f"2026-10-0{9 - i}") for i in range(pagamentos)]
    if casar:
        pag.confirmar_pagamento(c, fid, lids[0])
    return {"fid": fid}


@pytest.mark.parametrize(("pagamentos", "casar", "texto"), [
    (1, True, "Fatura importada. O pagamento do banco já está casado com ela."),
    (2, False, "Fatura importada. Escolha o pagamento do banco em Faturas e pagamentos, abaixo."),
    (0, False, "Fatura importada. O pagamento ainda não está no extrato: importe o extrato depois de pagar."),
])
def test_get_importar_com_fatura_importada_mostra_situacao(
        tmp_path: Path, pagamentos: int, casar: bool, texto: str) -> None:
    caminho, ids = _db(tmp_path, lambda c: _fatura_com(c, pagamentos, casar))
    for cli in _cliente(caminho):
        html = cli.get(f"/importar?fatura_importada={ids['fid']}").text
        assert texto in html and "Ver lançamentos da fatura" in html


@pytest.mark.parametrize("valor", ["abc", "999999", ""])
def test_fatura_importada_invalida_ignora(cliente: TestClient, valor: str) -> None:
    r = cliente.get(f"/importar?fatura_importada={valor}")
    assert r.status_code == 200 and "Fatura importada" not in r.text


def _falha(*_: object, **__: object) -> None:
    raise RuntimeError("x")


def test_resultado_mostra_casada_mesmo_se_conciliacao_falha(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    caminho, ids = _db(tmp_path, _so_fatura)
    monkeypatch.setattr("app.web.rotas.importar.conciliar", _falha)
    for cli in _cliente(caminho):
        html = _importar_csv(cli, ids["cc"], "09/10/2026;PAGAMENTO DE FATURA;-300,00\n")
        assert "casada com o pagamento de 09/10/2026" in html


def test_falha_nas_pendencias_do_resultado_nao_acusa_saldo(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    caminho, ids = _db(tmp_path, _so_fatura)
    monkeypatch.setattr("app.web.rotas.importar.pendencias", _falha)
    for cli in _cliente(caminho):
        html = _importar_csv(cli, ids["cc"], "09/10/2026;PAGAMENTO DE FATURA;-300,00\n")
        assert "não foi possível conferir o saldo" not in html
        assert "casada com o pagamento de 09/10/2026" in html


def test_falha_no_aviso_da_fatura_nao_derruba_importar(
        cliente: TestClient, db_web: tuple[Path, dict[str, int]],
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.web.rotas.importar.situacao_pagamento", _falha)
    r = cliente.get(f"/importar?fatura_importada={db_web[1]['fid']}")
    assert r.status_code == 200 and "Fatura importada" not in r.text


def test_falha_inesperada_ao_casar_mostra_mensagem_na_linha(
        cliente: TestClient, db_web: tuple[Path, dict[str, int]],
        monkeypatch: pytest.MonkeyPatch) -> None:
    _, ids = db_web
    monkeypatch.setattr("app.web.rotas.importar.confirmar_pagamento", _falha)
    r = cliente.post("/importar/fatura-pagamento/confirmar",
                     data={"fatura_id": ids["fid"], "lancamento_id": ids["l1"]})
    assert r.status_code == 200  # o HTMX só troca a linha em respostas 2xx
    assert "Não foi possível casar o pagamento. Nada foi alterado." in r.text


def test_falha_inesperada_no_casamento_de_pendente_mostra_mensagem(
        cliente: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.web.rotas.importar.confirmar_casamento", _falha)
    r = cliente.post("/importar/casamento/confirmar", data={"pendente_id": "1", "lancamento_id": "2"})
    assert r.status_code == 200
    assert "Não foi possível confirmar o casamento. Nada foi alterado." in r.text


def _dois_cartoes_mesmo_total(c: sqlite3.Connection) -> dict[str, int]:
    from app.dominio import faturas as dom
    from app.repo import contas as repo_contas
    from tests.test_fatura_pagamento import _fatura_lida
    cc, _, fid_a = _setup(c)
    outro = repo_contas.criar_conta(c, "Outro Cartao", "cartao", final_numero="8888")
    lida = _fatura_lida()
    lida.final_cartao = "8888"
    fid_b = dom.importar_fatura(c, lida, "h2", "g.pdf", outro, HOJE, [None]).fatura_id
    return {"a": fid_a, "b": fid_b, "lid": _pagto(c, cc, "2026-10-09")}


def test_casar_pelo_bloco_tira_o_pagamento_da_outra_fatura(tmp_path: Path) -> None:
    caminho, ids = _db(tmp_path, _dois_cartoes_mesmo_total)
    for cli in _cliente(caminho):
        antes = cli.get("/importar").text
        assert antes.count(f'name="lancamento_id" value="{ids["lid"]}"') == 2
        r = cli.post("/importar/fatura-pagamento/confirmar",
                     data={"fatura_id": ids["a"], "lancamento_id": ids["lid"], "retorno": "bloco"})
        assert r.status_code == 200 and 'id="faturas-pagamentos"' in r.text
        assert "Pagamento casado: fatura paga." in r.text
        assert f'name="lancamento_id" value="{ids["lid"]}"' not in r.text
        assert "Fatura Outro Cartao" in r.text  # a outra segue pendente, sem o pagamento


def test_bloco_mostra_mensagem_mesmo_quando_fica_vazio(cliente: TestClient,
                                                       db_web: tuple[Path, dict[str, int]]) -> None:
    _, ids = db_web
    r = cliente.post("/importar/fatura-pagamento/confirmar",
                     data={"fatura_id": ids["fid"], "lancamento_id": ids["l1"], "retorno": "bloco"})
    assert 'id="faturas-pagamentos"' in r.text and "Pagamento casado: fatura paga." in r.text
    assert "Fatura Cartao Teste" not in r.text


def test_erro_pelo_bloco_volta_no_bloco(cliente: TestClient,
                                        db_web: tuple[Path, dict[str, int]]) -> None:
    _, ids = db_web
    r = cliente.post("/importar/fatura-pagamento/confirmar",
                     data={"fatura_id": ids["fid"], "lancamento_id": "999999", "retorno": "bloco"})
    assert r.status_code == 200 and 'id="faturas-pagamentos"' in r.text
    assert "alerta erro" in r.text and "Fatura Cartao Teste" in r.text


def test_erro_da_pagina_nao_abre_o_bloco(tmp_path: Path) -> None:
    caminho, _ = _db(tmp_path, lambda c: {})
    for cli in _cliente(caminho):
        html = cli.get("/importar?reenviar=1").text  # página com mensagem de erro própria
        assert 'id="faturas-pagamentos"' not in html


def test_desfazer_no_resultado_atualiza_contagem_de_pendencias(tmp_path: Path) -> None:
    caminho, ids = _db(tmp_path, _so_fatura)
    for cli in _cliente(caminho):
        html = _importar_csv(cli, ids["cc"], "09/10/2026;PAGAMENTO DE FATURA;-300,00\n")
        assert 'id="pendencias-faturas"' in html and "precisa de você" not in html
        assert 'name="retorno" value="resultado"' in html
        r = cli.post("/importar/fatura-pagamento/desfazer",
                     data={"fatura_id": ids["fid"], "retorno": "resultado"})
        assert "voltou a pendente" in r.text
        assert 'id="pendencias-faturas" hx-swap-oob="true"' in r.text
        assert "1 pendência de fatura precisa de você" in r.text
