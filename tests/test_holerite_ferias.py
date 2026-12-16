"""Layout "Recibo de Férias" (dados inventados, posições do layout real)."""
import pytest

from app.importacao.holerite import ler_holerite
from app.importacao.holerite.leitor import interpretar
from app.importacao.holerite.modelo import LayoutNaoSuportado
from app.importacao.holerite.texto import Palavra

_LARG = 5.0


def _frase(x0: float, topo: float, frase: str) -> list[Palavra]:
    out, x = [], x0
    for w in frase.split():
        out.append(Palavra(x, x + _LARG * len(w), topo, w))
        x += _LARG * len(w) + 3
    return out


def _valor(x1: float, topo: float, texto: str) -> Palavra:
    return Palavra(x1 - _LARG * len(texto), x1, topo, texto)


def _linha(topo: float, esq: tuple[str, str] | None, dir_: tuple[str, str] | None) -> list[Palavra]:
    out: list[Palavra] = []
    if esq:
        out += _frase(12, topo, esq[0]) + [_valor(278, topo, esq[1])]
    if dir_:
        out += _frase(287, topo, dir_[0]) + [_valor(558, topo, dir_[1])]
    return out


def recibo(extras: list[tuple[str, str]] | None = None, total_prov: str = "4.000,00",
           total_desc: str = "900,00", liquido: str = "3.100,00",
           gozo: str = "05/01/2027") -> list[Palavra]:
    w = _frase(223, 62, "RECIBO DE FÉRIAS")
    w += _frase(11, 82, "Nome do empregado") + _frase(11, 91, "FULANO DE TESTE")
    w += (_frase(12, 126, "De Aquisição") + _frase(171, 126, "De Gozo das Férias")
          + _frase(332, 126, "De Abono") + _frase(489, 126, "Data de Retorno"))
    w += (_frase(12, 135, "01/03/2026 A 28/02/2027") + _frase(171, 135, gozo)
          + _frase(220, 135, "A 18/01/2027 = 14 Dias") + _frase(489, 135, "19/01/2027"))
    w += _frase(110, 223, "PROVENTOS") + _frase(387, 223, "DESCONTOS")
    linhas = [
        (("Férias:", "3.000,00"), ("Desconto da Previdência:", "300,00")),
        (("1/3 das Férias:", "1.000,00"), ("Desconto do imposto de Renda:", "0,00")),
        (("Abono de Férias:", "0,00"), None),
        (("1ª Parcela 13º Salário:", "0,00"), None),
    ] + [((r, v), None) for r, v in (extras if extras is not None else
                                      [("PENSAO INVENTADA FERIAS:", "500,00"),
                                       ("EMPRESTIMO FICTICIO FERIAS:", "100,00")])]
    for i, (esq, dir_) in enumerate(linhas):
        w += _linha(253 + 12 * i, esq, dir_)
    w += _frase(12, 423, "TOTAL DOS PROVENTOS:") + [_valor(278, 423, total_prov)]
    w += _frase(286, 423, "TOTAL DOS DESCONTOS:") + [_valor(558, 423, total_desc)]
    w += _frase(12, 440, "TOTAL LIQUIDO:") + [_valor(558, 440, liquido)]
    w += _frase(15, 619, "Recebi da firma ACME INVENTADA LTDA, estabelecida a Rua Um, 10")
    return w


def test_interpreta_recibo_de_ferias() -> None:
    h = interpretar(recibo())
    assert (h.tipo, h.competencia, h.data_prevista) == ("ferias", "2027-01", "2027-01-03")
    assert h.empresa == "ACME INVENTADA LTDA"
    assert (h.total_vencimentos_centavos, h.total_descontos_centavos, h.liquido_centavos) == (
        400000, 90000, 310000)
    assert [(i.descricao, i.natureza, i.valor_centavos) for i in h.itens] == [
        ("Férias", "provento", 300000), ("1/3 das Férias", "provento", 100000),
        ("PENSAO INVENTADA FERIAS", "desconto", 50000),
        ("EMPRESTIMO FICTICIO FERIAS", "desconto", 10000),
        ("Desconto da Previdência", "desconto", 30000)]
    assert h.conferencia().confere and h.avisos == []


def test_extra_a_esquerda_que_fecha_como_provento_continua_provento() -> None:
    h = interpretar(recibo(extras=[("GRATIFICACAO INVENTADA:", "200,00")],
                           total_prov="4.200,00", total_desc="300,00", liquido="3.900,00"))
    extra = next(i for i in h.itens if i.descricao == "GRATIFICACAO INVENTADA")
    assert extra.natureza == "provento" and h.conferencia().confere


def test_totais_que_nao_fecham_geram_aviso() -> None:
    h = interpretar(recibo(total_prov="9.999,00"))
    assert not h.conferencia().confere
    assert any("não confere" in a for a in h.avisos)


def test_sem_data_de_gozo_recusa() -> None:
    with pytest.raises(LayoutNaoSuportado):
        interpretar(recibo(gozo="--"))


def test_ler_holerite_aceita_recibo_de_uma_pagina(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.importacao.holerite.leitor.abrir_pdf", lambda c: [recibo()])
    assert ler_holerite(b"%PDF").tipo == "ferias"
    monkeypatch.setattr("app.importacao.holerite.leitor.abrir_pdf",
                        lambda c: [recibo(), recibo()])
    with pytest.raises(LayoutNaoSuportado, match="mais de um holerite"):
        ler_holerite(b"%PDF")
