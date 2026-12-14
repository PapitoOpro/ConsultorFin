"""Card "Até o fim do mês" (dados inventados)."""
from datetime import date

from app.dominio import fim_do_mes
from app.dominio.projecao import projetar
from app.repo.contas import criar_conta
from app.repo.lancamentos import inserir_manual

HOJE = date(2026, 12, 14)


def _conta(con, nome: str = "Corrente", tipo: str = "corrente", saldo: int = 100000) -> int:
    return criar_conta(con, nome, tipo, saldo_inicial_centavos=saldo, data_saldo_inicial="2026-01-01")


def _lanc(con, conta: int, data: str, valor: int, desc: str = "x", *, comp: bool = False,
          estimado: bool = False) -> int:
    i = inserir_manual(con, conta_id=conta, data=data, descricao=desc, valor_centavos=valor,
                       tipo="saida" if valor < 0 else "entrada", categoria_id=None,
                       compensado=comp, observacao=None, grupo_parcela_uuid=None)
    if estimado:
        con.execute("UPDATE lancamentos SET estimado = 1 WHERE id = ?", (i,))
    return i


def test_saldo_dia_a_dia_de_hoje_ao_ultimo_dia(con) -> None:
    c = _conta(con)
    _lanc(con, c, "2026-12-20", -30000, "Luz")
    _lanc(con, c, "2026-12-28", 50000, "Freela")
    _lanc(con, c, "2027-01-05", -99999)  # depois do mês: fora
    a = fim_do_mes.calcular(con, HOJE)
    assert a.pontos[0] == (HOJE, 100000) and a.pontos[-1] == (date(2026, 12, 31), 120000)
    assert len(a.pontos) == 18
    assert dict(a.pontos)[date(2026, 12, 19)] == 100000
    assert dict(a.pontos)[date(2026, 12, 20)] == 70000
    assert [p.descricao for p in a.previstos] == ["Luz", "Freela"]


def test_final_bate_com_o_primeiro_mes_da_projecao(con) -> None:
    c = _conta(con)
    cartao = _conta(con, "Cartão", "cartao", 0)
    _lanc(con, c, "2026-11-30", -5000)  # vencida
    _lanc(con, cartao, "2026-12-22", -40000)  # fatura pendente no cartão
    _lanc(con, c, "2026-12-01", -7000, comp=True)  # compensada: já está no saldo
    _lanc(con, c, "2026-12-27", -2000, estimado=True)
    a = fim_do_mes.calcular(con, HOJE)
    assert a.saldo_final_centavos == projetar(con, HOJE, 3)[0].saldo_final_centavos


def test_vencida_pesa_hoje_e_aparece_como_vencida(con) -> None:
    c = _conta(con)
    _lanc(con, c, "2026-12-02", -20000, "Atrasada")
    a = fim_do_mes.calcular(con, HOJE)
    assert a.pontos[0] == (HOJE, 80000)
    p = a.previstos[0]
    assert p.data == HOJE and p.vencimento == date(2026, 12, 2) and p.vencido
    j = fim_do_mes.para_json(a)["previstos"][0]
    assert (j["data"], j["vencimento"], j["vencido"]) == ("14/12", "02/12/2026", True)


def test_insight_primeiro_dia_negativo_com_a_causa(con) -> None:
    c = _conta(con)
    _lanc(con, c, "2026-12-20", -3000, "Pequena")
    _lanc(con, c, "2026-12-20", -150000, "Fatura Itaú")
    _lanc(con, c, "2026-12-26", -10000)
    i = fim_do_mes.insight(fim_do_mes.calcular(con, HOJE))
    assert i["tom"] == "ruim"
    assert i["texto"] == ("Fica negativo em 20/12, quando vence Fatura Itaú (R$ 1.500,00). "
                          "O menor saldo é - R$ 630,00 em 26/12.")
    assert i["destaque"] == "- R$ 630,00"


def test_insight_ja_negativo_hoje(con) -> None:
    _conta(con, saldo=-5000)
    i = fim_do_mes.insight(fim_do_mes.calcular(con, HOJE))
    assert i["tom"] == "ruim" and i["texto"].startswith("O saldo já está negativo hoje.")


def test_insight_positivo_e_sem_previstos(con) -> None:
    c = _conta(con)
    assert fim_do_mes.insight(fim_do_mes.calcular(con, HOJE)) == {
        "destaque": "R$ 1.000,00", "tom": "neutro", "texto": "Nada previsto até 31/12."}
    _lanc(con, c, "2026-12-18", -40000)
    i = fim_do_mes.insight(fim_do_mes.calcular(con, HOJE))
    assert i["tom"] == "bom"
    assert i["texto"] == "Fica positivo até 31/12; o menor saldo é R$ 600,00 em 18/12."


def test_ultimo_dia_do_mes_tem_um_ponto(con) -> None:
    _conta(con)
    a = fim_do_mes.calcular(con, date(2026, 12, 31))
    assert len(a.pontos) == 1


def test_json_limita_lista_e_marca_dias_com_movimento(con) -> None:
    c = _conta(con)
    for d in range(15, 26):
        _lanc(con, c, f"2026-12-{d}", -100)
    j = fim_do_mes.para_json(fim_do_mes.calcular(con, HOJE))
    assert len(j["previstos"]) == fim_do_mes.LIMITE_LISTA and j["restantes"] == 11 - fim_do_mes.LIMITE_LISTA
    marcados = [p["rotulo"] for p in j["pontos"] if p["movimento"]]
    assert marcados[0] == "15/12" and len(marcados) == 11
    assert j["saldo_hoje_fmt"] == "R$ 1.000,00" and isinstance(j["pontos"][0]["valor_centavos"], int)
