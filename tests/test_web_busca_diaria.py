"""Aviso da última busca automática no Gmail na tela Importar (dados inventados)."""
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import conectar
from app.dominio.busca_diaria import FUSO, ResultadoBusca, salvar
from app.main import create_app
from tests._consultor_base import criar_banco


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return criar_banco(tmp_path / "t.db", com_extrato=False)


@pytest.fixture
def cliente(db: Path) -> Iterator[TestClient]:
    with TestClient(create_app(db)) as c:
        yield c


def _salvar(db: Path, faturas: ResultadoBusca, notas: ResultadoBusca) -> None:
    con = conectar(db)
    try:
        salvar(con, datetime.now(FUSO), faturas, notas)
    finally:
        con.close()


def test_sem_registro_nao_mostra_aviso(cliente: TestClient) -> None:
    r = cliente.get("/importar")
    assert r.status_code == 200 and 'id="busca-gmail"' not in r.text


def test_mostra_ultima_busca(cliente: TestClient, db: Path) -> None:
    _salvar(db, ResultadoBusca(ok=True, novas=2), ResultadoBusca(ok=True, novas=1))
    texto = cliente.get("/importar").text
    assert 'id="busca-gmail"' in texto and "alerta info" in texto
    assert "Faturas novas: 2." in texto and "Notas novas: 1." in texto


def test_falha_destacada_e_escapada(cliente: TestClient, db: Path) -> None:
    _salvar(db, ResultadoBusca(ok=False, erro="<b>x</b>"), ResultadoBusca(ok=True))
    texto = cliente.get("/importar").text
    assert "Faturas: &lt;b&gt;x&lt;/b&gt;" in texto and "Faturas novas" not in texto
    assert "alerta info" not in texto
