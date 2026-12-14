"""Aba Cripto: leitura do retrato da Hyperliquid gravado pelo coletor. Valores inventados."""
import json
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.dominio import cripto
from app.main import create_app

AGORA = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)


def retrato_bruto(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "versao": 1, "gerado_em": "2026-12-14T14:30:00+00:00", "endereco_curto": "0xabab…abab", "dias": 0,
        "valor_total": 1234.5, "valor_perp": 1000.0, "sacavel": 200.0, "margem_usada": 50.0, "pnl_aberto": -3.25,
        "taxas": 4.0, "funding": -0.5, "volume": 9000.0,
        "saldos_spot": [{"ativo": "USDC", "total": 234.5, "em_ordens": 0.0}],
        "pnl_periodos": {"day": 1.5, "week": -2.0, "month": 10.0, "allTime": 34.5},
        "historico": {"allTime": [[1765000000000, 1200.0], [1765700000000, 1234.5]], "day": []},
        "posicoes": [{
            "ativo": "BTC", "lado": "long", "tamanho": 0.01, "valor": 1000.0, "entrada": 98000.0, "mark": 100000.0,
            "pnl": -3.25, "roe_pct": -6.5, "alavancagem": 20, "tipo_margem": "cruzada", "liquidacao": None,
            "margem": 50.0, "funding": -0.1}],
        "estatisticas": {
            "total": 2, "vencedores": 1, "perdedores": 1, "taxa_acerto": 50.0, "liquido": 6.0, "ganhos": 8.0,
            "perdas": -2.0, "maior_ganho": 8.0, "maior_perda": -2.0, "payoff": 4.0, "fator_lucro": 4.0,
            "duracao_media_ms": 60000},
        "por_ativo": [{"ativo": "ETH", "total": 2, "taxa_acerto": 50.0, "liquido": 6.0}],
        "trades_abertos": 1,
        "trades": [
            {"ativo": "ETH", "lado": "short", "parcial": False, "abertura_ms": 1765100000000,
             "fechamento_ms": 1765200000000, "entrada": 3000.0, "saida": 3010.0, "variacao_pct": -0.33,
             "pnl_bruto": -1.5, "taxas": 0.5, "funding": 0.0, "pnl_liquido": -2.0},
            {"ativo": "ETH", "lado": "long", "parcial": False, "abertura_ms": 1765300000000,
             "fechamento_ms": 1765400000000, "entrada": 3000.0, "saida": 3100.0, "variacao_pct": 3.33,
             "pnl_bruto": 9.0, "taxas": 1.0, "funding": 0.0, "pnl_liquido": 8.0},
        ],
        "falhas": [],
    }
    return {**base, **extra}


def gravar(caminho: Path, dados: Any) -> Path:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(json.dumps(dados), encoding="utf-8")
    return caminho


def test_ler_sem_arquivo_devolve_none(tmp_path: Path) -> None:
    assert cripto.ler(tmp_path / "nao-existe.json", AGORA) is None


def test_ler_monta_retrato(tmp_path: Path) -> None:
    r = cripto.ler(gravar(tmp_path / "c.json", retrato_bruto()), AGORA)
    assert r is not None and not r.desatualizado
    assert r.valor_total == 1234.5 and r.posicoes[0].liquidacao is None
    assert r.pnl_periodos[-1] == ("Desde o início", 34.5)
    assert r.trades[0].pnl_liquido == 8.0  # mais recente primeiro
    assert r.gerado_em.utcoffset() == timedelta(hours=-3)  # Brasília
    assert json.loads(cripto.historico_json(r))[-1] == [1765700000000, 1234.5]


def test_retrato_antigo_fica_desatualizado() -> None:
    r = cripto.montar(retrato_bruto(gerado_em="2026-12-14T10:00:00+00:00"), AGORA)
    assert r.desatualizado


@pytest.mark.parametrize("ruim", [
    [1, 2], retrato_bruto(versao=2), retrato_bruto(valor_total="1.234"), retrato_bruto(valor_total=float("nan")),
    retrato_bruto(gerado_em="ontem"), retrato_bruto(gerado_em="2026-12-14T10:00:00"),
    retrato_bruto(endereco_curto="x" * 100), retrato_bruto(posicoes=[{"ativo": "BTC"}]),
    retrato_bruto(historico={"allTime": [["a", 1.0]]}), retrato_bruto(trades_abertos=True),
])
def test_retrato_invalido_e_recusado(ruim: Any) -> None:
    with pytest.raises(cripto.RetratoIlegivel):
        cripto.montar(ruim, AGORA)


def test_arquivo_quebrado_e_recusado(tmp_path: Path) -> None:
    p = tmp_path / "c.json"
    p.write_text("{não é json", encoding="utf-8")
    with pytest.raises(cripto.RetratoIlegivel):
        cripto.ler(p, AGORA)


def test_formatar_usd() -> None:
    assert cripto.formatar_usd(1234.5) == "US$ 1.234,50"
    assert cripto.formatar_usd(-3.25) == "- US$ 3,25"
    assert cripto.formatar_usd(3.25, sinal=True) == "+ US$ 3,25"
    assert cripto.formatar_usd(-0.001, sinal=True) == "US$ 0,00"
    assert cripto.formatar_usd(None) == "-"
    assert cripto.formatar_preco(0.00012345) == "US$ 0,00012345"
    assert cripto.formatar_preco(98000) == "US$ 98.000,00"


@pytest.fixture
def cliente(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("CONSULTORFIN_CRIPTO_ARQUIVO", str(tmp_path / "hl" / "carteira.json"))
    with TestClient(create_app(tmp_path / "t.db")) as c:
        yield c


def test_aba_aparece_no_cabecalho(cliente: TestClient) -> None:
    assert 'href="/investimentos/cripto"' in cliente.get("/investimentos").text


def test_tela_vazia_sem_retrato(cliente: TestClient) -> None:
    r = cliente.get("/investimentos/cripto")
    assert r.status_code == 200 and "Ainda não chegaram dados da Hyperliquid" in r.text
    assert 'aria-current="page">Cripto' in r.text


def test_tela_com_retrato(cliente: TestClient, tmp_path: Path) -> None:
    gravar(tmp_path / "hl" / "carteira.json", retrato_bruto(gerado_em=datetime.now(timezone.utc).isoformat()))
    t = cliente.get("/investimentos/cripto").text
    assert "US$ 1.234,50" in t and "Ganho de US$ 34,50 desde o início" in t
    assert "BTC" in t and "Comprado" in t and "20x" in t
    assert 'id="cripto-grafico"' in t and "/static/js/cripto.js" in t
    assert "Os dados são de" not in t


def test_tela_com_retrato_quebrado_mostra_erro(cliente: TestClient, tmp_path: Path) -> None:
    gravar(tmp_path / "hl" / "carteira.json", {"versao": 99})
    r = cliente.get("/investimentos/cripto")
    assert r.status_code == 200 and "Não consegui ler os dados da Hyperliquid" in r.text


def test_dados_da_api_sao_escapados(cliente: TestClient, tmp_path: Path) -> None:
    bruto = retrato_bruto(gerado_em=datetime.now(timezone.utc).isoformat())
    bruto["posicoes"][0]["ativo"] = "<script>x"
    gravar(tmp_path / "hl" / "carteira.json", bruto)
    t = cliente.get("/investimentos/cripto").text
    assert "<script>x" not in t and "&lt;script&gt;x" in t
