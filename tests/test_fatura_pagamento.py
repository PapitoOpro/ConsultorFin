"""Casamento de pagamento bancário x fatura (dados inventados)."""
import sqlite3
from datetime import date

import pytest

from app.dominio import faturas as dom
from app.dominio import faturas_pagamento as pag
from app.importacao.fatura.modelo import FaturaLida, ItemFatura
from app.repo import contas as repo_contas
from app.repo import faturas as repo_faturas
from app.repo import lancamentos as repo_lanc

HOJE = date(2026, 10, 27)


def _fatura_lida(venc: str = "2026-10-10", valor: int = -30000) -> FaturaLida:
    item = ItemFatura(data="2026-09-15", descricao="LOJA INVENTADA", valor_centavos=valor,
                      tipo="compra", parcela_atual=None, parcela_total=None,
                      final_cartao="9999", categoria_banco=None)
    f = FaturaLida(emissor="Banco Teste", bandeira="Visa", produto="Gold", final_cartao="9999",
                   data_vencimento=venc, data_fechamento=None, total_impresso_centavos=0,
                   ajustes_resumo_centavos=0, itens=[item])
    f.total_impresso_centavos = f.calculado_centavos
    return f


def _setup(con: sqlite3.Connection) -> tuple[int, int, int]:
    cc = repo_contas.criar_conta(con, "Corrente Teste", "corrente")
    cartao = repo_contas.criar_conta(con, "Cartao Teste", "cartao", final_numero="9999")
    r = dom.importar_fatura(con, _fatura_lida(), "h1", "f.pdf", cartao, HOJE, [None])
    return cc, cartao, r.fatura_id


def _pagto(con: sqlite3.Connection, conta: int, data: str, valor: int = -30000,
           tipo: str = "pagamento_fatura") -> int:
    lid = repo_lanc.inserir_manual(con, conta_id=conta, data=data, descricao="PAG FATURA X",
                                   valor_centavos=valor, tipo=tipo, categoria_id=None,
                                   compensado=True, observacao=None)
    con.commit()
    return lid


def test_propor_so_valor_exato_e_janela_7_dias(con: sqlite3.Connection) -> None:
    cc, cartao, fid = _setup(con)
    perto = _pagto(con, cc, "2026-10-11")
    longe = _pagto(con, cc, "2026-10-03")  # -7 dias: ainda na janela
    _pagto(con, cc, "2026-10-18")  # +8 dias: fora
    _pagto(con, cc, "2026-10-10", valor=-29999)  # valor diferente
    _pagto(con, cc, "2026-10-10", tipo="transferencia")  # não é pagamento de fatura
    _pagto(con, cartao, "2026-10-10")  # conta-cartão
    props = pag.propor_pagamentos(con, fid)
    assert [p.lancamento_id for p in props] == [perto, longe]
    assert props[0].fatura_id == fid and props[0].data == "2026-10-11"
    assert props[0].valor_centavos == -30000
    assert props[0].pontuacao > props[1].pontuacao


def test_confirmar_marca_paga_e_nao_conta_duas_vezes(con: sqlite3.Connection) -> None:
    cc, _, fid = _setup(con)
    lid = _pagto(con, cc, "2026-10-09")
    pag.confirmar_pagamento(con, fid, lid)
    fat = repo_faturas.obter(con, fid)
    assert fat["pagamento_lancamento_id"] == lid
    linha = repo_lanc.obter(con, int(fat["lancamento_id"]))
    assert (linha["compensado"], linha["data_compensacao"]) == (1, "2026-10-09")
    assert pag.propor_pagamentos(con, fid) == []
    with pytest.raises(pag.PagamentoInvalido, match="já está paga"):
        pag.confirmar_pagamento(con, fid, lid)


def test_desfazer_volta_a_pendente_e_pagamento_conta_de_novo(con: sqlite3.Connection) -> None:
    cc, _, fid = _setup(con)
    lid = _pagto(con, cc, "2026-10-09")
    pag.confirmar_pagamento(con, fid, lid)
    pag.desfazer_pagamento(con, fid)
    fat = repo_faturas.obter(con, fid)
    assert fat["pagamento_lancamento_id"] is None
    linha = repo_lanc.obter(con, int(fat["lancamento_id"]))
    assert (linha["compensado"], linha["data_compensacao"]) == (0, None)
    assert [p.lancamento_id for p in pag.propor_pagamentos(con, fid)] == [lid]
    with pytest.raises(pag.PagamentoInvalido, match="não está paga"):
        pag.desfazer_pagamento(con, fid)


def test_pagamento_de_outra_fatura_rejeitado(con: sqlite3.Connection) -> None:
    cc, cartao, fid = _setup(con)
    r2 = dom.importar_fatura(con, _fatura_lida("2026-11-10"), "h2", "g.pdf", cartao, HOJE, [None])
    lid = _pagto(con, cc, "2026-10-10")
    pag.confirmar_pagamento(con, fid, lid)
    with pytest.raises(pag.PagamentoInvalido, match="outra fatura"):
        pag.confirmar_pagamento(con, r2.fatura_id, lid)
    # fora da janela / valor diferente / tipo errado
    longe = _pagto(con, cc, "2026-10-20")
    with pytest.raises(pag.PagamentoInvalido, match="vencimento"):
        pag.confirmar_pagamento(con, r2.fatura_id, longe)
    errado = _pagto(con, cc, "2026-11-10", valor=-99_999_999)
    with pytest.raises(pag.PagamentoInvalido, match="maior"):
        pag.confirmar_pagamento(con, r2.fatura_id, errado)
    saida = _pagto(con, cc, "2026-11-10", tipo="transferencia")
    with pytest.raises(pag.PagamentoInvalido, match="pagamento de fatura"):
        pag.confirmar_pagamento(con, r2.fatura_id, saida)
    with pytest.raises(pag.PagamentoInvalido, match="não encontrad"):
        pag.confirmar_pagamento(con, r2.fatura_id + 99, saida)
    with pytest.raises(pag.PagamentoInvalido, match="não encontrad"):
        pag.confirmar_pagamento(con, r2.fatura_id, saida + 99)
    assert repo_faturas.obter(con, r2.fatura_id)["pagamento_lancamento_id"] is None


def test_confirmar_recusa_linha_da_fatura_ausente(con: sqlite3.Connection) -> None:
    cc, _, fid = _setup(con)
    lid = _pagto(con, cc, "2026-10-10")
    linha = int(repo_faturas.obter(con, fid)["lancamento_id"])
    con.execute("UPDATE lancamentos SET tipo = 'saida' WHERE id = ?", (linha,))
    con.commit()
    with pytest.raises(pag.PagamentoInvalido, match="Lançamento da fatura"):
        pag.confirmar_pagamento(con, fid, lid)
    assert repo_faturas.obter(con, fid)["pagamento_lancamento_id"] is None
    assert repo_lanc.obter(con, linha)["compensado"] == 0


def test_saida_do_banco_com_valor_exato_casa_e_vira_pagamento_de_fatura(con: sqlite3.Connection) -> None:
    cc, _, fid = _setup(con)
    lid = _pagto(con, cc, "2026-10-09", tipo="saida")
    assert [p.lancamento_id for p in pag.propor_pagamentos(con, fid)] == [lid]
    pag.confirmar_pagamento(con, fid, lid)
    assert repo_lanc.obter(con, lid)["tipo"] == "pagamento_fatura"


def test_casar_automaticamente_so_com_candidata_unica(con: sqlite3.Connection) -> None:
    cc, _, fid = _setup(con)
    _pagto(con, cc, "2026-10-09")
    _pagto(con, cc, "2026-10-10")
    assert pag.casar_automaticamente(con) == []  # ambíguo: o usuário escolhe
    assert repo_faturas.obter(con, fid)["pagamento_lancamento_id"] is None


def test_casar_automaticamente_casa_candidata_unica(con: sqlite3.Connection) -> None:
    cc, _, fid = _setup(con)
    lid = _pagto(con, cc, "2026-10-09", tipo="saida")
    assert pag.casar_automaticamente(con) == [fid]
    assert repo_faturas.obter(con, fid)["pagamento_lancamento_id"] == lid
    assert pag.casar_automaticamente(con) == []  # idempotente


def test_pagamento_parcial_e_proposto_so_sem_exato_e_confirmavel(con: sqlite3.Connection) -> None:
    cc, _, fatura_id = _setup(con)
    parcial = _pagto(con, cc, "2026-10-09", valor=-10000)
    assert pag.propor_pagamentos(con, fatura_id, parciais=False) == []
    props = pag.propor_pagamentos(con, fatura_id)
    assert [(p.lancamento_id, p.parcial) for p in props] == [(parcial, True)]
    assert pag.casar_automaticamente(con) == []
    pag.confirmar_pagamento(con, fatura_id, parcial)


def test_importar_extrato_informa_faturas_casadas(con: sqlite3.Connection) -> None:
    from app.importacao.base import LinhaImportada, ResultadoLeitura
    from app.importacao.servico import importar

    class _Parser:
        def ler(self, conteudo: bytes) -> ResultadoLeitura:
            return ResultadoLeitura(linhas=[
                LinhaImportada("2026-10-09", "PAGAMENTO DE FATURA", -30000),
                LinhaImportada("2026-10-09", "PIX INVENTADO", -500)])

    cc, _, fid = _setup(con)
    resumo = importar(con, cc, "e.csv", b"e", _Parser(), HOJE)  # type: ignore[arg-type]
    assert resumo.faturas_casadas == [fid]
