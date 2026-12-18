"""Investimentos (extrato Clear): leitor, classificação, importação sem duplicar, tela e consultor.

O .xlsx é gerado aqui, com valores inventados e o mesmo layout do extrato real."""
import io
import json
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.consultor import cli
from app.db import conectar, migrar
from app.dominio import investimentos as dom
from app.importacao.clear import ClearIlegivel, ler_extrato_clear, parece_extrato_clear
from app.main import create_app
from app.repo.investimentos import todos as repo_todos

# (movimentação, liquidação, descrição, valor, saldo) do mais recente para o mais antigo
LINHAS: list[tuple[date, date, str, float, float]] = [
    (date(2026, 11, 18), date(2026, 11, 19), "AJUSTE DAY-TRADE PR. 18/11/2026 NC. 1 WIN", 41.0, 0.0),
    (date(2026, 11, 18), date(2026, 11, 19), "IRRF S/DAY-TRADE PR. 18/11/2026 NC. 1", -0.41, 0.0),
    (date(2026, 11, 18), date(2026, 11, 19), "LIQUIDO DAS OPERAÇÕES BM&F PR. 18/11/2026 NC. 1", -1.3, 0.0),
    (date(2026, 11, 16), date(2026, 11, 16), "RENDIMENTOS DE CLIENTES FIIX11 S/    4", 0.55, 0.0),
    (date(2026, 11, 9), date(2026, 11, 9), "ESTORNO DEBITO COMPRAS FIIX11   S/ 1,00   05/11/26", 8.25, 0.0),
    (date(2026, 11, 5), date(2026, 11, 9), "OPERAÇÕES EM BOLSA PR 05/11/2026 NOTA Nº 1", -8.25, 0.0),
    (date(2026, 10, 30), date(2026, 10, 30), "Transferência recebida da conta digital", 100.0, 0.0),
]
# saldo coerente: ajusta a coluna de saldo para a cadeia fechar a partir de 0
_saldo = 0.0
_ajustadas: list[tuple[date, date, str, float, float]] = []
for mov, liq, desc, valor, _ in reversed(LINHAS):
    _saldo = round(_saldo + valor, 2)
    _ajustadas.append((mov, liq, desc, valor, _saldo))
LINHAS = list(reversed(_ajustadas))


def xlsx(linhas: list[tuple[date, date, str, float, float]] = LINHAS, conta: str = "99999999",
         saldo_total: float | None = None, projecoes: float = 0) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws["G2"] = "Extrato da conta"
    ws["B5"] = "NOME INVENTADO"
    ws["G5"] = f"Conta Clear: {conta}"
    ws["B11"] = "Projeções futuras"
    ws["G11"] = projecoes
    ws["B12"] = "Saldo total projetado"
    ws["G12"] = linhas[0][4] if saldo_total is None else saldo_total
    for j, t in enumerate(("Movimentação", "Liquidação", "Lançamento", None, "Valor (R$)", "Saldo (R$)")):
        ws.cell(row=14, column=2 + j, value=t)
    for i, (mov, liq, desc, valor, saldo) in enumerate(linhas):
        for j, v in enumerate((datetime.combine(mov, datetime.min.time()),
                               datetime.combine(liq, datetime.min.time()), desc, None, valor, saldo)):
            ws.cell(row=15 + i, column=2 + j, value=v)
    ws.cell(row=15 + len(linhas) + 1, column=2, value="Lançamentos futuros")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def con() -> Iterator[Any]:
    c = conectar(":memory:")
    migrar(c)
    yield c
    c.close()


def test_leitor_extrai_conta_linhas_cronologicas_e_saldo_informado() -> None:
    e = ler_extrato_clear(xlsx())
    assert e.conta == "99999999" and len(e.linhas) == len(LINHAS)
    assert e.linhas[0].data == "2026-10-30" and e.linhas[0].valor_centavos == 10000
    assert e.linhas[-1].saldo_centavos == e.saldo_informado_centavos == 13984
    assert e.linhas[3].descricao == "RENDIMENTOS DE CLIENTES FIIX11 S/ 4"  # espaços normalizados


def test_saldo_informado_desconta_lancamentos_futuros() -> None:
    # o total projetado já inclui o que ainda não liquidou
    e = ler_extrato_clear(xlsx(saldo_total=-860.16, projecoes=-1000.0))
    assert e.saldo_informado_centavos == e.linhas[-1].saldo_centavos == 13984


def test_leitor_recusa_arquivos_que_nao_sao_extrato_clear() -> None:
    assert parece_extrato_clear(xlsx()) is True
    assert parece_extrato_clear(b"nao e xlsx") is False
    with pytest.raises(ClearIlegivel):
        ler_extrato_clear(b"a;b\n1;2")
    with pytest.raises(ClearIlegivel):
        ler_extrato_clear(xlsx(conta="sem-numero"))


@pytest.mark.parametrize("descricao,valor,esperada", [
    ("Transferência recebida da conta digital", 10000, "aporte"),
    ("Transferência enviada para conta digital", -5000, "resgate"),
    ("AJUSTE DAY-TRADE PR. 16/11/2026 NC. 1 WDO", -1500, "day_trade"),
    ("IRRF S/DAY-TRADE PR. 17/11/2026 NC. 1", -13, "custos"),
    ("LIQUIDO DAS OPERAÇÕES BMF PR. 16/11/2026 NC. 1", -175, "custos"),
    ("OPERAÇÕES EM BOLSA PR 11/11/2026 NOTA Nº 9", -12340, "ativos"),
    ("ESTORNO DEBITO COMPRAS FIIX11 S/ 1,00 05/11/26", 825, "ativos"),
    ("RENDIMENTOS DE CLIENTES DIVD11 S/ 1", 9, "proventos"),
    ("DIFERENÇA DE RECOMPRA - COMPRADOR D7 OUTRO", 190, "outros"),
    ("ALGO DESCONHECIDO", 1, "outros"),
    ("PIX RECEBIDO FULANO", 500000, "aporte"),
    ("TED RECEBIDA BCO 341", 100000, "aporte"),
    ("DEPÓSITO EM CONTA", 50000, "aporte"),
    ("PIX ENVIADO", -20000, "resgate"),
    ("RETIRADA PARA CONTA", -20000, "resgate"),
    ("CREDITADO EM CONTA", 1, "outros"),  # 'ted' dentro de palavra não conta
    ("TED BCO 999 AGE 1 CTA 1 - RECEBIMENTO DE TED - SPB", 123400, "aporte"),
    ("MULTA S/ SALDO DEVEDOR EM C/C NO DIA ANTERIOR - ref:02/01/2026", -500, "custos"),
    ("PIS E COFINS S/ MULTA - ref:02/01/2026", -20, "custos"),
])
def test_classificacao(descricao: str, valor: int, esperada: str) -> None:
    assert dom.classificar(descricao, valor) == esperada


def test_importacao_nao_duplica_e_resume_por_mes(con: Any) -> None:
    e = ler_extrato_clear(xlsx())
    r1 = dom.importar_extrato(con, e, "a.xlsx", datetime(2026, 11, 19))
    assert (r1.novos, r1.ignorados, r1.aviso) == (len(LINHAS), 0, None)
    r2 = dom.importar_extrato(con, e, "a.xlsx", datetime(2026, 11, 19))
    assert (r2.novos, r2.ignorados) == (0, len(LINHAS))
    assert con.execute("SELECT COUNT(*) FROM inv_lancamentos").fetchone()[0] == len(LINHAS)

    res = dom.resumo(con)
    assert [m.mes for m in res.meses] == ["2026-10", "2026-11"]
    nov = res.meses[1]
    assert nov.day_trade_bruto == 4100 and nov.custos == -171
    assert nov.day_trade_liquido == 3929 and nov.proventos == 55
    assert nov.ativos == 0  # compra de 8,25 e o estorno dela
    assert nov.aportes_liquidos_acum == 10000 and nov.resultado_acum == 3984
    assert res.saldo_caixa == 13984 and res.ultima_data == "2026-11-18"


def test_importacao_sobreposta_so_acrescenta_linhas_novas(con: Any) -> None:
    dom.importar_extrato(con, ler_extrato_clear(xlsx(LINHAS[2:])), "a.xlsx", datetime(2026, 11, 10))
    r = dom.importar_extrato(con, ler_extrato_clear(xlsx()), "b.xlsx", datetime(2026, 11, 19))
    assert r.novos == 2 and r.ignorados == len(LINHAS) - 2


def test_aviso_quando_saldo_do_arquivo_nao_confere(con: Any) -> None:
    ruim = list(LINHAS)
    mov, liq, desc, valor, _ = ruim[1]
    ruim[1] = (mov, liq, desc, valor, 999.0)
    r = dom.importar_extrato(con, ler_extrato_clear(xlsx(ruim)), "r.xlsx", datetime(2026, 11, 19))
    assert r.aviso is not None and "não bate" in r.aviso


def test_modulo_nao_toca_nas_contas_nem_lancamentos(con: Any) -> None:
    dom.importar_extrato(con, ler_extrato_clear(xlsx()), "a.xlsx", datetime(2026, 11, 19))
    assert con.execute("SELECT COUNT(*) FROM lancamentos").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM contas").fetchone()[0] == 0


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "t.db"


@pytest.fixture
def cliente(db: Path) -> Iterator[TestClient]:
    with TestClient(create_app(db)) as c:
        yield c


def _enviar(cliente: TestClient, conteudo: bytes, nome: str = "extrato.xlsx") -> Any:
    return cliente.post("/investimentos/importar", files={"arquivo": (nome, conteudo)})


def test_tela_vazia_e_importacao_pela_web(cliente: TestClient) -> None:
    r = cliente.get("/investimentos")
    assert r.status_code == 200 and "Nenhum extrato importado" in r.text
    r = _enviar(cliente, xlsx())
    assert r.status_code == 200
    assert "Extrato importado" in r.text and "Patrimônio na corretora" in r.text
    assert "Resultado mês a mês" in r.text and "Variação dos ativos" in r.text
    assert "a custo" in r.text and "Taxas e impostos" in r.text
    assert "AJUSTE DAY-TRADE" not in r.text  # lançamentos ficam em tela própria
    assert "NOME INVENTADO" not in r.text
    r = _enviar(cliente, xlsx())
    assert f"0 novos, {len(LINHAS)} já existentes" in r.text


def test_filtro_por_categoria_e_mes(cliente: TestClient) -> None:
    _enviar(cliente, xlsx())
    r = cliente.get("/investimentos/lancamentos?mes=2026-11&categoria=proventos")
    assert "RENDIMENTOS DE CLIENTES" in r.text and "AJUSTE DAY-TRADE" not in r.text
    assert "Total da seleção" in r.text and "R$ 0,55" in r.text
    assert cliente.get("/investimentos/lancamentos?mes=lixo&categoria=xx").status_code == 200


@pytest.mark.parametrize("nome,conteudo", [("e.csv", b"a;b"), ("e.xlsx", b"nao e planilha"),
                                           ("e.xlsx", xlsx(conta="sem-numero"))])
def test_envio_invalido_nao_grava(cliente: TestClient, db: Path, nome: str, conteudo: bytes) -> None:
    r = _enviar(cliente, conteudo, nome)
    assert r.status_code == 400 and "Traceback" not in r.text
    con = conectar(db)
    try:
        assert con.execute("SELECT COUNT(*) FROM inv_lancamentos").fetchone()[0] == 0
    finally:
        con.close()


def test_importar_exibe_aba_investimentos(cliente: TestClient) -> None:
    assert 'action="/investimentos/importar"' in cliente.get("/importar").text


def test_consultor_investimentos(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    con = conectar(db)
    try:
        migrar(con)
        dom.importar_extrato(con, ler_extrato_clear(xlsx()), "a.xlsx", datetime(2026, 11, 19))
        con.commit()
    finally:
        con.close()

    def rodar(*args: str) -> tuple[int, dict[str, Any]]:
        capsys.readouterr()
        codigo = cli.main([*args, "--db", str(db), "--hoje", "2026-11-19"])
        return codigo, json.loads(capsys.readouterr().out)

    codigo, r = rodar("investimentos")
    assert codigo == 0 and r["mes"] == "2026-11" and "a custo" in r["nota"]
    assert r["mes_atual"]["day_trade_liquido_centavos"] == 3929 and len(r["meses"]) == 2
    codigo, r = rodar("investimentos", "--mes", "2026-10")
    assert r["mes"] == "2026-10" and r["mes_atual"]["aportes_centavos"] == 10000
    codigo, r = rodar("investimentos", "--mes", "10/2026")
    assert codigo != 0 and "erro" in r


# ---- posição de custódia da B3 --------------------------------------------------------------
from app.importacao.b3_posicao import (  # noqa: E402
    PosicaoIlegivel, data_do_nome, ler_posicao_b3, parece_posicao_b3)

ABAS_B3 = {
    "Acoes": (["Produto", "Instituição", "Conta", "Código de Negociação", "Tipo", "Quantidade",
               "Preço de Fechamento", "Valor Atualizado"],
              [("ACME3 - ACME INVENTADA", "X", "99999999", "ACME3", "ON", 3, 12.5, 37.5)]),
    "ETF": (["Produto", "Instituição", "Conta", "Código de Negociação", "Tipo", "Quantidade",
             "Preço de Fechamento", "Valor Atualizado"],
            [("IDXX11 - INDICE INVENTADO", "X", "99999999", "IDXX11", "Ações", 3, 61.2, 183.6)]),
}


def xlsx_b3(abas: dict[str, Any] = ABAS_B3, conta: str | None = None) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for titulo, (cab, linhas) in abas.items():
        ws = wb.create_sheet(titulo)
        ws.append(cab)
        for l in linhas:
            ws.append([conta if (conta is not None and i == 2) else v for i, v in enumerate(l)])
        ws.append([])
        ws.append([""] * (len(cab) - 1) + ["Total"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_leitor_b3_le_todas_as_abas_e_data_do_nome() -> None:
    p = ler_posicao_b3(xlsx_b3(), "posicao-2026-11-19-16-25-15.xlsx")
    assert p.data == "2026-11-19" and p.conta == "99999999"
    assert [(a.codigo, a.quantidade, a.valor_centavos) for a in p.ativos] == [
        ("ACME3", 3.0, 3750), ("IDXX11", 3.0, 18360)]
    assert p.ativos[0].classe == "Acoes" and p.ativos[1].preco_centavos == 6120
    assert data_do_nome("qualquer.xlsx") is None and data_do_nome("posicao-2026-13-40.xlsx") is None


def test_b3_nao_confunde_com_extrato_clear() -> None:
    assert parece_posicao_b3(xlsx_b3()) and not parece_extrato_clear(xlsx_b3())
    assert parece_extrato_clear(xlsx()) and not parece_posicao_b3(xlsx())
    with pytest.raises(PosicaoIlegivel):
        ler_posicao_b3(xlsx_b3(conta="abc"), "posicao-2026-11-19.xlsx")


def test_importar_posicao_substitui_a_mesma_data_e_guarda_historico(con: Any) -> None:
    p = ler_posicao_b3(xlsx_b3(), "posicao-2026-11-19-1.xlsx")
    assert dom.importar_posicao(con, p, datetime(2026, 11, 19)).total_centavos == 22110
    dom.importar_posicao(con, p, datetime(2026, 11, 19, 18))
    assert con.execute("SELECT COUNT(*) FROM inv_posicoes").fetchone()[0] == 2
    outra = dict(ABAS_B3)
    outra["ETF"] = (ABAS_B3["ETF"][0], [("IDXX11 - X", "X", "99999999", "IDXX11", "A", 4, 60.0, 240.0)])
    dom.importar_posicao(con, ler_posicao_b3(xlsx_b3(outra), "posicao-2026-11-20-1.xlsx"),
                         datetime(2026, 11, 20))
    c = dom.carteira_atual(con)
    assert c is not None and c.data == "2026-11-20" and c.total_centavos == 3750 + 24000
    assert c.ativos[0]["codigo"] == "IDXX11"  # maior valor primeiro
    assert con.execute("SELECT COUNT(DISTINCT data) FROM inv_posicoes").fetchone()[0] == 2


def test_web_importa_posicao_e_mostra_carteira(cliente: TestClient) -> None:
    r = cliente.post("/investimentos/importar",
                     files={"arquivo": ("posicao-2026-11-19-16-25-15.xlsx", xlsx_b3())})
    assert r.status_code == 200 and "Posição de 19/11/2026 importada" in r.text
    assert "Carteira atual" in r.text and "ACME3" in r.text and "R$ 221,10" in r.text
    _enviar(cliente, xlsx())
    t = cliente.get("/investimentos").text
    assert "Patrimônio na corretora" in t and "Variação dos ativos" in t and "(a custo" not in t


def test_web_arquivo_xlsx_desconhecido(cliente: TestClient) -> None:
    wb = Workbook()
    wb.active["A1"] = "qualquer"
    buf = io.BytesIO()
    wb.save(buf)
    r = cliente.post("/investimentos/importar", files={"arquivo": ("x.xlsx", buf.getvalue())})
    assert r.status_code == 400 and "Não reconheci" in r.text


def test_consultor_traz_carteira(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    con = conectar(db)
    try:
        migrar(con)
        dom.importar_posicao(con, ler_posicao_b3(xlsx_b3(), "posicao-2026-11-19-1.xlsx"),
                             datetime(2026, 11, 19))
        con.commit()
    finally:
        con.close()
    capsys.readouterr()
    assert cli.main(["investimentos", "--db", str(db), "--hoje", "2026-11-19"]) == 0
    r = json.loads(capsys.readouterr().out)
    assert r["sem_extrato"] is True and r["carteira"]["total_centavos"] == 22110
    assert r["patrimonio"]["patrimonio_centavos"] == 22110 and r["patrimonio"]["ganho_pct"] is None
    assert r["carteira"]["ativos"][0]["codigo"] == "IDXX11"


def test_resultado_diario_conta_so_dias_operados(con: Any) -> None:
    dom.importar_extrato(con, ler_extrato_clear(xlsx()), "a.xlsx", datetime(2026, 11, 19))
    e = dom.resultado_diario(repo_todos(con))
    assert [(d.data, d.liquido_centavos) for d in e.dias] == [("2026-11-18", 4100 - 41 - 130)]
    assert (e.positivos, e.negativos, e.taxa_acerto, e.total_centavos) == (1, 0, 100, 3929)
    assert e.melhor == e.pior


def test_resultado_diario_vazio_e_com_perda() -> None:
    assert dom.resultado_diario([]).taxa_acerto is None
    linhas = [{"data": "2026-11-16", "categoria": "day_trade", "valor_centavos": -1800},
              {"data": "2026-11-16", "categoria": "custos", "valor_centavos": -260},
              {"data": "2026-11-17", "categoria": "day_trade", "valor_centavos": 2600},
              {"data": "2026-11-17", "categoria": "custos", "valor_centavos": -55},
              {"data": "2026-11-17", "categoria": "ativos", "valor_centavos": -48210}]
    e = dom.resultado_diario(linhas)
    assert [d.liquido_centavos for d in e.dias] == [-2060, 2545]
    assert e.taxa_acerto == 50 and e.pior.data == "2026-11-16" and e.melhor.data == "2026-11-17"


def test_tela_mostra_calendario_do_day_trade(cliente: TestClient) -> None:
    assert "inv-calendario" not in cliente.get("/investimentos").text
    _enviar(cliente, xlsx())
    t = cliente.get("/investimentos").text
    assert 'id="inv-calendario"' in t and "Taxa de acerto" in t and "2026-11-18" in t


def test_lancamentos_em_tela_propria_no_mesmo_menu(cliente: TestClient) -> None:
    vazio = cliente.get("/investimentos/lancamentos")
    assert vazio.status_code == 200 and "Nenhum extrato importado" in vazio.text
    _enviar(cliente, xlsx())
    t = cliente.get("/investimentos/lancamentos").text
    assert "AJUSTE DAY-TRADE" in t and 'aria-current="page">Lançamentos' in t
    assert 'href="/investimentos?mes=' in t and 'aria-current="page" class' not in t
    assert 'aria-current="page"' in cliente.get("/investimentos").text  # menu lateral e aba Resumo


def test_taxas_e_impostos_separam_irrf_de_taxas(con: Any) -> None:
    dom.importar_extrato(con, ler_extrato_clear(xlsx()), "a.xlsx", datetime(2026, 11, 19))
    nov = dom.resumo(con).meses[1]
    assert (nov.irrf, nov.taxas, nov.custos) == (-41, -130, -171)
    j = dom.mes_json(nov)
    assert j["irrf_centavos"] == -41 and j["taxas_centavos"] == -130


def test_tela_mostra_taxas_e_impostos(cliente: TestClient) -> None:
    _enviar(cliente, xlsx())
    t = cliente.get("/investimentos").text
    assert "Taxas e impostos" in t and "IRRF no mês" in t and "Taxas no mês" in t
    assert "- R$ 1,71" in t and "Total desde o início" in t


from app.importacao.b3_movimentacao import (  # noqa: E402
    MovimentacaoIlegivel, ler_movimentacao_b3, parece_movimentacao_b3)

CAB_MOV = ["Entrada/Saída", "Data", "Movimentação", "Produto", "Instituição", "Quantidade",
           "Preço unitário", "Valor da Operação"]
CORRETORA = "CORRETORA INVENTADA S/A"
# Como a B3 entrega: mais recente primeiro, datas em texto, "-" sem valor, futuros com quantidade 0.
MOVS: list[tuple[Any, ...]] = [
    ("Credito", "02/12/2026", "Transferência - Liquidação", "IDXX11 - INDICE INVENTADO", CORRETORA, 2, 50.0, 100.0),
    ("Debito", "01/12/2026", "Transferência - Liquidação", "ACME3 - ACME INVENTADA", CORRETORA, 25, 10.0, 250.0),
    ("Credito", "27/11/2026", "Transferência - Liquidação", "ACME3 - ACME INVENTADA", CORRETORA, 5, 11.0, 55.0),
    ("Debito", "24/11/2026", "Venda", "Futuro - WINZ26", CORRETORA, 0, 100100, "-"),
    ("Credito", "24/11/2026", "Compra", "Futuro - WINZ26", CORRETORA, 0, 100000, "-"),
    ("Credito", "20/11/2026", "Transferência - Liquidação", "NOVO11 - FUNDO INVENTADO", CORRETORA, 4, 7.0, 28.0),
    ("Credito", "19/11/2026", "Transferência - Liquidação", "ACME3 - ACME INVENTADA", CORRETORA, 17, 12.5, 212.5),
    ("Credito", "16/11/2026", "Rendimento", "IDXX11 - INDICE INVENTADO", CORRETORA, 1, 0.2, 0.2),
    ("Credito", "16/11/2026", "Atualização", "IDXX11 - INDICE INVENTADO", CORRETORA, 1, "-", "-"),
]


def xlsx_mov(linhas: list[tuple[Any, ...]] = MOVS) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Movimentação"
    ws.append(CAB_MOV)
    for l in linhas:
        ws.append(list(l))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_leitor_movimentacao_b3() -> None:
    m = ler_movimentacao_b3(xlsx_mov()).movimentos
    assert len(m) == 9 and m[0].data == "2026-12-02" and m[0].entrada and m[0].codigo == "IDXX11"
    assert (m[1].entrada, m[1].quantidade, m[1].preco_centavos, m[1].valor_centavos) == (False, 25.0, 1000, 25000)
    assert m[3].futuro and m[3].codigo == "WINZ26" and m[3].valor_centavos is None
    assert m[8].tipo == "Atualização" and m[8].preco_centavos is None


def test_movimentacao_nao_confunde_com_posicao_nem_extrato() -> None:
    assert parece_movimentacao_b3(xlsx_mov())
    assert not parece_posicao_b3(xlsx_mov()) and not parece_extrato_clear(xlsx_mov())
    assert not parece_movimentacao_b3(xlsx_b3()) and not parece_movimentacao_b3(xlsx())
    with pytest.raises(MovimentacaoIlegivel):
        ler_movimentacao_b3(xlsx_mov([("Talvez", "02/12/2026", "X", "ACME3 - A", CORRETORA, 1, 1, 1)]))
    with pytest.raises(MovimentacaoIlegivel):
        ler_movimentacao_b3(xlsx_mov([]))


def test_importar_movimentacao_nao_duplica(con: Any) -> None:
    r = dom.importar_movimentacao(con, ler_movimentacao_b3(xlsx_mov()), datetime(2026, 12, 7))
    assert (r.lidos, r.novos, r.futuros) == (9, 7, 2)
    assert (r.periodo_inicio, r.periodo_fim) == ("2026-11-16", "2026-12-02")
    assert r.proventos_centavos == 20 and r.nao_aplicados == ["Atualização"]
    repetido = [*MOVS, MOVS[-3]]  # mesma liquidação duas vezes no dia: as duas valem
    r2 = dom.importar_movimentacao(con, ler_movimentacao_b3(xlsx_mov(repetido)), datetime(2026, 12, 7))
    assert r2.novos == 1 and r2.proventos_centavos == 0
    assert con.execute("SELECT COUNT(*) FROM inv_movimentacoes").fetchone()[0] == 8


def test_carteira_soma_movimentacao_a_partir_do_dia_da_posicao(con: Any) -> None:
    dom.importar_posicao(con, ler_posicao_b3(xlsx_b3(), "posicao-2026-11-19-1.xlsx"), datetime(2026, 11, 19))
    dom.importar_movimentacao(con, ler_movimentacao_b3(xlsx_mov()), datetime(2026, 12, 7))
    c = dom.carteira_atual(con)
    assert c is not None and c.data == "2026-11-19" and c.b3_ate == "2026-12-02"
    # ACME3: 3 + 17 (19/11) + 5 - 25 = 0 sai da carteira; o rendimento de 16/11 é anterior à posição
    assert [(a["codigo"], a["quantidade"], a["preco_centavos"], a["valor_centavos"]) for a in c.ativos] == [
        ("IDXX11", 5.0, 5000, 25000), ("NOVO11", 4.0, 700, 2800)]
    assert c.ativos[0]["classe"] == "ETF" and c.ativos[1]["classe"] == ""
    assert dom.carteira_json(c)["b3_ate"] == "2026-12-02" and c.confere and c.so_clear == []


def test_carteira_so_com_movimentacao(con: Any) -> None:
    dom.importar_movimentacao(con, ler_movimentacao_b3(xlsx_mov()), datetime(2026, 12, 7))
    c = dom.carteira_atual(con)
    assert c is not None and c.data is None
    assert {a["codigo"]: a["quantidade"] for a in c.ativos} == {"IDXX11": 2.0, "NOVO11": 4.0}


def test_web_importa_movimentacao(cliente: TestClient) -> None:
    cliente.post("/investimentos/importar",
                 files={"arquivo": ("posicao-2026-11-19-16-25-15.xlsx", xlsx_b3())})
    r = _enviar(cliente, xlsx_mov(), "movimentacao-2026-12-07-10-00-00.xlsx")
    assert r.status_code == 200 and "Movimentação da B3 de 16/11/2026 a 02/12/2026 importada" in r.text
    assert "7 movimentos novos" in r.text and "2 de contratos futuros ignorados" in r.text
    assert "movimentação da B3 até 02/12/2026" in r.text and "NOVO11" in r.text
    assert "Guardados, mas sem mudar a carteira: Atualização" in r.text
    r = _enviar(cliente, xlsx_mov(), "movimentacao-2026-12-07-10-00-00.xlsx")
    assert "0 movimentos novos" in r.text


from app.dominio import notas_negociacao as dom_notas  # noqa: E402
from app.importacao.nota_negociacao import Negocio, NotaLida, interpretar_texto  # noqa: E402


def nota_acoes(numero: str, pregao: str, liquidacao: str,
               negocios: list[tuple[str, str, int, int]]) -> NotaLida:
    """negocios: (lado, codigo, quantidade, preco_centavos)."""
    ns = [Negocio(l, c, "", q, p, "VISTA", (q * p) * (1 if l == "V" else -1), 0) for l, c, q, p in negocios]
    oper = sum(n.valor_centavos for n in ns)
    return NotaLida(numero=numero, data=pregao, negocios=ns, tipo="bovespa", operacoes_centavos=oper,
                    liquido_centavos=oper - 10, custos_centavos=-10, data_liquidacao=liquidacao)


def _base_b3(con: Any) -> None:
    dom.importar_posicao(con, ler_posicao_b3(xlsx_b3(), "posicao-2026-11-19-1.xlsx"), datetime(2026, 11, 19))
    dom.importar_movimentacao(con, ler_movimentacao_b3(xlsx_mov()), datetime(2026, 12, 7))


def test_notas_da_clear_entram_depois_da_b3(con: Any) -> None:
    _base_b3(con)
    dom_notas.importar_nota(con, nota_acoes("9", "2026-12-04", "2026-12-08",
                                            [("C", "ACME3", 10, 1200), ("C", "IDXX11", 1, 5200)]),
                            datetime(2026, 12, 4))
    c = dom.carteira_atual(con)
    assert c is not None and c.so_clear == ["2026-12-08"] and c.confere
    q = {a["codigo"]: (a["quantidade"], a["preco_centavos"], a["valor_centavos"]) for a in c.ativos}
    assert q == {"IDXX11": (6.0, 5200, 31200), "ACME3": (10.0, 1200, 12000), "NOVO11": (4.0, 700, 2800)}


def test_nota_que_nao_bate_com_a_b3_vira_aviso_e_vale_a_b3(con: Any) -> None:
    _base_b3(con)
    dom_notas.importar_nota(con, nota_acoes("8", "2026-11-27", "2026-12-01", [("V", "ACME3", 20, 1000)]),
                            datetime(2026, 11, 27))
    c = dom.carteira_atual(con)
    assert c is not None and not c.confere
    assert c.divergencias == [dom.Divergencia("2026-12-01", "ACME3", -20.0, -25.0)]
    assert "ACME3" not in {a["codigo"] for a in c.ativos}  # B3: 3 + 17 + 5 - 25 = 0


def test_nota_que_bate_com_a_b3_confere(cliente: TestClient, db: Path) -> None:
    con = conectar(db)
    try:
        _base_b3(con)
        dom_notas.importar_nota(con, nota_acoes("8", "2026-11-27", "2026-12-01", [("V", "ACME3", 25, 1000)]),
                                datetime(2026, 11, 27))
        con.commit()
    finally:
        con.close()
    t = cliente.get("/investimentos").text
    assert "Notas da Clear e movimentação da B3 conferem até 02/12/2026" in t and "não batem" not in t


def test_patrimonio_contra_o_que_foi_colocado(con: Any) -> None:
    dom.importar_extrato(con, ler_extrato_clear(xlsx()), "e.xlsx", datetime(2026, 11, 20))
    sem_posicao = dom.patrimonio(con, None)
    assert sem_posicao is not None and sem_posicao.carteira_a_custo and sem_posicao.variacao_ativos == 0
    assert sem_posicao.aportado == 10000 and sem_posicao.caixa == int(round(LINHAS[0][4] * 100))
    dom.importar_posicao(con, ler_posicao_b3(xlsx_b3(), "posicao-2026-11-19-1.xlsx"), datetime(2026, 11, 19))
    dom_notas.importar_nota(con, nota_acoes("7", "2026-11-25", "2026-11-27", [("C", "IDXX11", 1, 5000)]),
                            datetime(2026, 11, 25))
    p = dom.patrimonio(con, dom.carteira_atual(con))
    assert p is not None and not p.carteira_a_custo
    assert p.caixa == sem_posicao.caixa - 5010  # a nota ainda não liquidada já sai do caixa
    assert p.carteira == 3750 + 4 * 5000 and p.total == p.caixa + p.carteira
    assert p.ganho == p.day_trade_bruto + p.taxas_impostos + p.proventos + p.outros + p.variacao_ativos
    assert p.ganho_pct == round(100 * p.ganho / 10000, 1)


def test_ticker_fracionario_da_nota_conta_como_o_ativo() -> None:
    from tests.test_nota_negociacao import TEXTO_BOV
    n = interpretar_texto(TEXTO_BOV.replace("XXXX11 CI", "ACME3F ON"))
    assert n.negocios[0].mercadoria == "ACME3"


def test_nota_sem_codigo_e_traduzida_pela_b3_e_pelo_nome(con: Any) -> None:
    _base_b3(con)
    # 19/11: a B3 liquidou ACME3 +17; a nota da Clear só traz o nome de pregão com marcas
    dom_notas.importar_nota(con, nota_acoes("5", "2026-11-17", "2026-11-19",
                                            [("C", "ACME PN EJ N1 @", 7, 1300), ("C", "ACME PN N1 @#", 10, 1300)]),
                            datetime(2026, 11, 17))
    # depois da B3: mesmo nome (aprendido pela quantidade) e um ETF reconhecido pelo nome e classe
    dom_notas.importar_nota(con, nota_acoes("6", "2026-12-04", "2026-12-08",
                                            [("C", "ACME PN N1 @", 10, 1285), ("C", "INDICE CI ER @", 1, 5800),
                                             ("C", "OUTRA ON D", 5, 1000), ("V", "OUTRA ON D#", 5, 1010)]),
                            datetime(2026, 12, 4))
    assert dom.nome_da_nota("ACME PN EJ N1 @") == "ACME PN N1" and dom.nome_da_nota("ACME3") == "ACME3"
    c = dom.carteira_atual(con)
    assert c is not None and c.confere and c.so_clear == ["2026-12-08"]
    q = {a["codigo"]: (a["quantidade"], a["preco_centavos"]) for a in c.ativos}
    assert q == {"ACME3": (10.0, 1285), "IDXX11": (6.0, 5800), "NOVO11": (4.0, 700)}


def test_migracao_23_tira_aporte_de_outros(tmp_path: Path) -> None:
    from app.db import MIGRACOES
    c = conectar(tmp_path / "m.db")
    try:
        for i, m in enumerate(MIGRACOES[:22]):
            m(c)
            c.execute(f"PRAGMA user_version = {i + 1}")
        imp = c.execute("INSERT INTO inv_importacoes (arquivo_nome, conta_corretora, periodo_inicio,"
                        " periodo_fim, total_lidos, total_novos, criado_em)"
                        " VALUES ('e', '1', '2026-12-01', '2026-12-01', 2, 2, 'x')").lastrowid
        for ordem, (desc, valor) in enumerate((("PIX RECEBIDO FULANO", 500000), ("ALGO DESCONHECIDO", 1))):
            c.execute("INSERT INTO inv_lancamentos (uuid, conta_corretora, data, data_liquidacao, descricao,"
                      " valor_centavos, saldo_centavos, categoria, ordem, chave, importacao_id)"
                      " VALUES (?, '1', '2026-12-01', '2026-12-01', ?, ?, 0, 'outros', ?, ?, ?)",
                      (f"u{ordem}", desc, valor, ordem, f"k{ordem}", imp))
        c.commit()
        migrar(c)
        cats = [r[0] for r in c.execute("SELECT categoria FROM inv_lancamentos ORDER BY ordem")]
        assert cats == ["aporte", "outros"]
    finally:
        c.close()



def _l(data: str, categoria: str, valor: int, descricao: str = "", **extra: Any) -> dict[str, Any]:
    return {"data": data, "categoria": categoria, "valor_centavos": valor, "descricao": descricao, **extra}


def test_day_trade_ignora_multa_e_custo_de_nota_de_bolsa() -> None:
    e = dom.resultado_diario([
        _l("2026-01-05", "day_trade", 1000), _l("2026-01-05", "custos", -100, "LIQUIDO DAS OPERAÇÕES BM&F"),
        _l("2026-01-05", "custos", -500, "MULTA S/ SALDO DEVEDOR"),
        _l("2026-01-05", "custos", -70, "Custos operacionais (nota de negociação)", mercado="bovespa")])
    assert [d.liquido_centavos for d in e.dias] == [900]


def test_metricas_do_day_trade() -> None:
    dias = [("2026-01-05", 1000), ("2026-01-06", -400), ("2026-01-07", 600), ("2026-01-08", -1200),
            ("2026-01-09", -100)]
    e = dom.resultado_diario([_l(d, "day_trade", v) for d, v in dias])
    assert (e.ganhos_centavos, e.perdas_centavos) == (1600, -1700)
    assert e.profit_factor == round(1600 / 1700, 2)
    assert (e.ganho_medio_centavos, e.perda_media_centavos) == (800, -567)
    assert e.payoff == round(800 / 567, 2) and e.expectativa_centavos == -20
    assert e.drawdown == dom.Drawdown(1300, "2026-01-07", "2026-01-09")  # pico 1200 -> fundo -100


def test_drawdown_desde_o_inicio_e_sem_perdas() -> None:
    e = dom.resultado_diario([_l("2026-01-05", "day_trade", -300), _l("2026-01-06", "day_trade", 100)])
    assert e.drawdown == dom.Drawdown(300, "", "2026-01-05")
    so_ganho = dom.resultado_diario([_l("2026-01-05", "day_trade", 300)])
    assert so_ganho.drawdown is None and so_ganho.profit_factor is None and so_ganho.payoff is None


def test_darf_compensa_prejuizo_irrf_e_minimo() -> None:
    linhas = [
        _l("2026-01-05", "day_trade", -10000), _l("2026-01-05", "custos", -200, "LIQUIDO DAS OPERAÇÕES BM&F"),
        _l("2026-02-05", "day_trade", 50000), _l("2026-02-05", "custos", -300, "LIQUIDO DAS OPERAÇÕES BMF"),
        _l("2026-02-05", "custos", -500, "IRRF S/DAY-TRADE"),
        _l("2026-02-06", "custos", -900, "MULTA S/ SALDO DEVEDOR"),  # não abate o imposto
        _l("2026-03-05", "day_trade", 2000), _l("2026-03-05", "custos", -20, "IRRF S/DAY-TRADE"),
        _l("2026-04-06", "day_trade", 4000)]
    jan, fev, mar, abr = dom.darf_day_trade(linhas)
    assert (jan.resultado_centavos, jan.darf_centavos, jan.prejuizo_a_compensar_centavos) == (-10200, 0, 10200)
    assert (fev.prejuizo_compensado_centavos, fev.base_centavos, fev.imposto_centavos) == (10200, 39500, 7900)
    assert (fev.irrf_usado_centavos, fev.darf_centavos, fev.vencimento) == (500, 7400, "2026-03-31")
    assert (mar.imposto_centavos, mar.irrf_usado_centavos, mar.darf_centavos) == (400, 20, 0)  # R$ 3,80 acumula
    assert abr.darf_centavos == 800 + 380 and abr.vencimento == "2026-05-29"  # 31/05 é domingo


def test_irrf_que_sobra_passa_para_o_mes_seguinte_so_no_mesmo_ano() -> None:
    linhas = [_l("2026-11-05", "day_trade", -1000), _l("2026-11-05", "custos", -30, "IRRF S/DAY-TRADE"),
              _l("2026-12-05", "day_trade", 1000), _l("2026-12-05", "custos", -10, "IRRF S/DAY-TRADE"),
              _l("2027-01-05", "day_trade", 100000)]
    nov, dez, jan = dom.darf_day_trade(linhas)
    assert nov.irrf_a_compensar_centavos == 30 and dez.prejuizo_a_compensar_centavos == 0
    assert dez.irrf_a_compensar_centavos == 40 and jan.irrf_usado_centavos == 0


def test_rentabilidade_pondera_aporte_pelo_tempo(con: Any) -> None:
    dom.importar_extrato(con, ler_extrato_clear(xlsx()), "e.xlsx", datetime(2026, 11, 20))
    # único aporte: R$ 100 em 30/10; patrimônio de R$ 90 em 09/11 (10 dias)
    r = dom.rentabilidade(con, 9000, date(2026, 11, 9))
    assert r is not None and r.dias == 10 and r.capital_medio_centavos == 10000
    assert r.resultado_centavos == -1000 and r.pct == -10.0
    assert dom.rentabilidade(con, 9000, date(2026, 10, 30)) is None


def test_tela_mostra_indicadores_tecnicos(cliente: TestClient) -> None:
    envio = cliente.post("/investimentos/importar",
                         files={"arquivo": ("e.xlsx", xlsx(), "application/octet-stream")})
    t = envio.text
    assert "Rentabilidade (Modified Dietz)" in t and "Capital médio investido" in t
    assert "DARF do day-trade · 11/2026" in t and "Prejuízo a compensar" in t
    assert "Profit factor" in t and "Payoff" in t and "Drawdown máximo" in t
