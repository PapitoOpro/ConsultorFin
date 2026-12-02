"""Login do Cloudflare Access no meio de um envio: o navegador volta com GET a uma rota só POST."""
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def cliente(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(tmp_path / "t.db")) as c:
        yield c


def test_get_em_rota_de_envio_volta_para_a_tela_com_aviso(cliente: TestClient) -> None:
    r = cliente.get("/importar/confirmar", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/importar?reenviar=1"
    pagina = cliente.get(r.headers["location"])
    assert pagina.status_code == 200
    assert "Nada foi gravado" in pagina.text


def test_rota_sem_tela_propria_volta_ao_inicio(cliente: TestClient) -> None:
    r = cliente.get("/cheque-especial/dias", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?reenviar=1"


def test_fatura_volta_para_importar(cliente: TestClient) -> None:
    r = cliente.get("/faturas/confirmar", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/importar?reenviar=1"


def test_htmx_e_outros_metodos_mantem_405(cliente: TestClient) -> None:
    assert cliente.get("/importar/confirmar", headers={"HX-Request": "true"}).status_code == 405
    assert cliente.put("/importar/confirmar").status_code == 405
