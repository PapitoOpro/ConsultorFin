"""Layout "Extrato conta corrente" do Itaú em PDF (dados fictícios)."""

from app.importacao.itau_pdf import ParserItauPdf, juntar_linhas

TEXTO = """FULANO DE TAL
CPF: 000.000.000-00 agência: 0000 conta: 12345-6
Extrato conta corrente
Período de visualização: 02/11/2026 até 05/11/2026 Emitido em: 05/11/2026 08:00:00
Lançamentos futuros
Saídas futuras
Data Lançamentos Descrição Valor (R$) Saldo (R$)
07/11/2026 MENSALIDADE PLANO -42,50
Lançamentos
Data Lançamentos Descrição Valor (R$) Saldo (R$)
05/11/2026 PAGAMENTO DE IMPOSTO IOF -10,00
04/11/2026 50,00
04/11/2026 PIX RECEBIDO EMPRESA X 150,00
03/11/2026 100,00
03/11/2026 PIX ENVIADO BELTRANO -300,00
02/11/2026 PIX RECEBIDO CICLANO 10,00
31/10/2026 PIX RECEBIDO CICLANO 20,00
01/11/2026 170,00
Posição consolidada
Descrição Valor
(=) saldo total disponível R$ 40,00
"""


def test_ignora_futuros_e_recupera_sinal_dos_saldos() -> None:
    r = ParserItauPdf.ler_texto(TEXTO)
    assert [(l.data, l.valor_centavos) for l in r.linhas] == [
        ("2026-11-05", -1000), ("2026-11-04", 15000), ("2026-11-03", -30000),
        ("2026-11-02", 1000), ("2026-10-31", 2000)]
    # o banco imprime o saldo diário sem o "-"
    assert r.saldos_dia == {"2026-11-04": 5000, "2026-11-03": -10000}
    assert r.saldo_anterior == ("2026-10-30", 17000)
    assert r.periodo == ("2026-11-02", "2026-11-05")
    assert r.conta_numero == "123456" and not r.erros


def test_saldo_que_nao_fecha_vira_erro() -> None:
    r = ParserItauPdf.ler_texto(TEXTO.replace("04/11/2026 50,00", "04/11/2026 51,00"))
    assert "2026-11-04" not in r.saldos_dia
    assert any("04/11/2026" in e.mensagem for e in r.erros)


def _palavras(top: float, *itens: tuple[float, str]) -> list[dict[str, object]]:
    return [{"top": top, "x0": x, "text": t} for x, t in itens]


def test_junta_descricao_quebrada_por_coluna() -> None:
    palavras = (
        _palavras(10, (40, "10/11/2026"), (100, "PAGAMENTO"), (140, "QR"), (256, "LOJA"), (440, "-2,00"))
        + _palavras(27, (100, "CODE"), (256, "MODELO"))
        + _palavras(43, (256, "LTDA"))
        + _palavras(90, (40, "Posição"), (100, "consolidada")))
    assert juntar_linhas(palavras) == [
        "10/11/2026 PAGAMENTO QR CODE LOJA MODELO LTDA -2,00", "Posição consolidada"]
