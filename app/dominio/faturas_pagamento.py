"""Casamento do pagamento bancário (tipo 'pagamento_fatura') com a fatura importada."""
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from app.dominio.faturas import RegistroNaoEncontrado, _escrita
from app.repo import contas as repo_contas
from app.repo import faturas as repo
from app.repo import lancamentos as repo_lanc

JANELA_DIAS = 7
DIAS_PENDENCIA = 90  # faturas e pagamentos mais antigos que isso saem da tela Importar


class PagamentoInvalido(ValueError):
    """Casamento recusado (mensagem em português, própria para o usuário)."""


class FaturaNaoEncontrada(PagamentoInvalido, RegistroNaoEncontrado):
    def __init__(self) -> None:
        super().__init__("Fatura não encontrada.")


@dataclass(frozen=True)
class PropostaPagamento:
    fatura_id: int
    lancamento_id: int
    data: str
    valor_centavos: int
    pontuacao: float
    descricao: str = ""  # descrição da linha do banco (texto externo: sempre escapar)
    parcial: bool = False  # pagamento menor que o total (o resto fica financiado)


@dataclass(frozen=True)
class FaturaCasavel:
    """Fatura a pagar que propõe casar com um pagamento do banco."""
    fatura_id: int
    data_vencimento: str


def _fatura(con: Any, fatura_id: int) -> Any:
    fat = repo.obter(con, fatura_id)
    if fat is None:
        raise FaturaNaoEncontrada()
    return fat


def _janela(fat: Any) -> tuple[str, str]:
    venc = date.fromisoformat(str(fat["data_vencimento"]))
    delta = timedelta(days=JANELA_DIAS)
    return (venc - delta).isoformat(), (venc + delta).isoformat()


def _dias(fat: Any, data_iso: str) -> int:
    return abs((date.fromisoformat(data_iso) - date.fromisoformat(str(fat["data_vencimento"]))).days)


def propor_pagamentos(con: Any, fatura_id: int, parciais: bool = True) -> list[PropostaPagamento]:
    """Pagamentos livres com o valor exato do total impresso e data no vencimento ± 7 dias,
    mais próximos primeiro; sem nenhum exato, e com `parciais`, os de valor menor (pagamento
    parcial, a confirmar pelo usuário). Fatura já paga: nenhuma proposta."""
    fat = _fatura(con, fatura_id)
    if fat["pagamento_lancamento_id"] is not None:
        return []
    ini, fim = _janela(fat)
    total = -int(fat["total_impresso_centavos"])
    rows = repo_lanc.pagamentos_fatura_livres(con, total, ini, fim)
    parcial = False
    if not rows and parciais:
        rows, parcial = repo_lanc.pagamentos_fatura_livres(con, total, ini, fim, parcial=True), True
    props = [PropostaPagamento(fatura_id, int(r["id"]), str(r["data"]), int(r["valor_centavos"]),
                               round(1 - _dias(fat, str(r["data"])) / (JANELA_DIAS + 1), 3),
                               str(r["descricao"]), parcial)
             for r in rows]
    return sorted(props, key=lambda p: (-p.pontuacao, p.lancamento_id))


def fatura_para_pagamento(con: Any, lancamento_id: int) -> FaturaCasavel | None:
    """Fatura a pagar que proporia casar com este pagamento (mesmas regras de
    propor_pagamentos: valor exato, vencimento ± 7 dias); None se não houver."""
    lanc = repo_lanc.obter(con, lancamento_id)
    if lanc is None or lanc["tipo"] != "pagamento_fatura" or not lanc["compensado"]:
        return None
    if repo.por_pagamento(con, lancamento_id) is not None:
        return None
    conta = repo_contas.obter(con, int(lanc["conta_id"]))
    if conta is None or conta["tipo"] == "cartao":
        return None
    dia = date.fromisoformat(str(lanc["data"]))
    delta = timedelta(days=JANELA_DIAS)
    for fat in repo.a_pagar_por_total(con, -int(lanc["valor_centavos"]),
                                      (dia - delta).isoformat(), (dia + delta).isoformat()):
        if fat["lancamento_id"] is not None:
            return FaturaCasavel(int(fat["id"]), str(fat["data_vencimento"]))
    return None


def _validar(con: Any, fat: Any, lancamento_id: int) -> Any:
    if fat["pagamento_lancamento_id"] is not None:
        raise PagamentoInvalido("Esta fatura já está paga.")
    if fat["lancamento_id"] is None:
        raise PagamentoInvalido("Fatura sem lançamento.")
    lanc = repo_lanc.obter(con, lancamento_id)
    if lanc is None:
        raise PagamentoInvalido("Lançamento não encontrado.")
    if lanc["tipo"] not in ("pagamento_fatura", "saida") or not lanc["compensado"]:
        raise PagamentoInvalido("O lançamento não é um pagamento de fatura compensado.")
    conta = repo_contas.obter(con, int(lanc["conta_id"]))
    if conta is None or conta["tipo"] == "cartao":
        raise PagamentoInvalido("O pagamento precisa sair de uma conta bancária.")
    if repo.por_pagamento(con, lancamento_id) is not None:
        raise PagamentoInvalido("Este pagamento já está casado com outra fatura.")
    pago = -int(lanc["valor_centavos"])
    if not 0 < pago <= int(fat["total_impresso_centavos"]):
        raise PagamentoInvalido("O valor do pagamento é maior que o total da fatura.")
    if _dias(fat, str(lanc["data"])) > JANELA_DIAS:
        raise PagamentoInvalido(f"O pagamento está a mais de {JANELA_DIAS} dias do vencimento.")
    return lanc


def confirmar_pagamento(con: Any, fatura_id: int, lancamento_id: int) -> None:
    """Fatura paga na data do banco; a linha do banco deixa de contar como gasto."""
    with _escrita(con):
        fat = _fatura(con, fatura_id)
        lanc = _validar(con, fat, lancamento_id)
        data = str(lanc["data_compensacao"] or lanc["data"])
        if repo_lanc.definir_compensacao_fatura(con, int(fat["lancamento_id"]), data) != 1:
            raise PagamentoInvalido("Lançamento da fatura não encontrado.")
        # Pagamento parcial: a linha vale o que saiu do banco; o resíduo vem na fatura seguinte.
        repo_lanc.definir_valor_fatura(con, int(fat["lancamento_id"]), int(lanc["valor_centavos"]))
        if lanc["tipo"] == "saida":
            repo_lanc.atualizar_tipo(con, lancamento_id, "pagamento_fatura")
        repo.marcar_pagamento(con, fatura_id, lancamento_id)


def casar_automaticamente(con: Any) -> list[int]:
    """Casa fatura e pagamento do banco quando a ligação é inequívoca: exatamente uma saída livre
    com o total da fatura no vencimento ± 7 dias e nenhuma outra fatura disputando essa saída.
    Devolve os ids das faturas casadas, pelo vencimento; ambíguas ficam para o usuário."""
    casadas: list[int] = []
    for fat in repo.a_pagar(con):
        props = propor_pagamentos(con, int(fat["id"]), parciais=False)
        if len(props) != 1 or repo.recusado(con, int(fat["id"]), props[0].lancamento_id):
            continue  # ambíguo, ou o dono já desfez este par
        lanc = repo_lanc.obter(con, props[0].lancamento_id)
        if lanc is None:
            continue
        dia = date.fromisoformat(str(lanc["data"]))
        delta = timedelta(days=JANELA_DIAS)
        rivais = [f for f in repo.a_pagar_por_total(
            con, -int(lanc["valor_centavos"]), (dia - delta).isoformat(), (dia + delta).isoformat())
            if f["lancamento_id"] is not None]
        if len(rivais) != 1:
            continue
        if repo_lanc.existe_pendente_equivalente(
                con, int(lanc["conta_id"]), int(lanc["valor_centavos"]),
                (dia - delta).isoformat(), (dia + delta).isoformat()):
            continue  # um lançamento pendente do usuário pode ser o dono desta linha
        try:
            confirmar_pagamento(con, int(fat["id"]), props[0].lancamento_id)
        except PagamentoInvalido:
            continue
        casadas.append(int(fat["id"]))
    return casadas


def desfazer_pagamento(con: Any, fatura_id: int) -> None:
    """Fatura volta a pendente; o pagamento do banco volta a contar como gasto. O par fica
    registrado como recusado: o casamento automático não o refaz (à mão, continua possível)."""
    with _escrita(con):
        fat = _fatura(con, fatura_id)
        if fat["pagamento_lancamento_id"] is None:
            raise PagamentoInvalido("Esta fatura não está paga.")
        if fat["lancamento_id"] is not None:
            repo_lanc.definir_compensacao_fatura(con, int(fat["lancamento_id"]), None)
            repo_lanc.definir_valor_fatura(con, int(fat["lancamento_id"]),
                                           -int(fat["total_impresso_centavos"]))
        repo.registrar_recusa(con, fatura_id, int(fat["pagamento_lancamento_id"]))
        repo.marcar_pagamento(con, fatura_id, None)


@dataclass(frozen=True)
class FaturaPendente:
    """Fatura a pagar e os pagamentos do banco que poderiam quitá-la."""
    fatura_id: int
    conta_nome: str
    data_vencimento: str
    total_centavos: int
    propostas: list[PropostaPagamento]


@dataclass(frozen=True)
class PagamentoSemFatura:
    """Pagamento de fatura do banco sem fatura importada para casar."""
    lancamento_id: int
    data: str
    descricao: str  # texto externo: sempre escapar
    valor_centavos: int


@dataclass(frozen=True)
class Pendencias:
    faturas: list[FaturaPendente]
    pagamentos: list[PagamentoSemFatura]

    @property
    def vazio(self) -> bool:
        return not self.faturas and not self.pagamentos


@dataclass(frozen=True)
class FaturaCasada:
    fatura_id: int
    conta_nome: str
    data_vencimento: str
    pagamento_data: str
    valor_centavos: int  # valor da linha do banco (negativo)


def _propostas_da_tela(con: Any, fatura_id: int) -> list[PropostaPagamento]:
    """Propostas da fatura; parcial só de linha marcada como pagamento de fatura (uma compra
    comum menor que o total não vira candidata a pagamento parcial)."""
    def serve(p: PropostaPagamento) -> bool:
        if not p.parcial:
            return True
        lanc = repo_lanc.obter(con, p.lancamento_id)
        return lanc is not None and lanc["tipo"] == "pagamento_fatura"
    return [p for p in propor_pagamentos(con, fatura_id) if serve(p)]


def pendencias(con: Any, hoje: date) -> Pendencias:
    """Faturas a pagar que já podem ter pagamento (vencimento entre hoje − 90 e hoje + 7 dias),
    com as propostas, e pagamentos de fatura dos últimos 90 dias sem fatura proposta para eles."""
    venc_max = (hoje + timedelta(days=JANELA_DIAS)).isoformat()
    data_min = (hoje - timedelta(days=DIAS_PENDENCIA)).isoformat()
    faturas = [FaturaPendente(int(f["id"]), str(f["conta_nome"]), str(f["data_vencimento"]),
                              int(f["total_impresso_centavos"]),
                              _propostas_da_tela(con, int(f["id"])))
               for f in repo.a_pagar_ate(con, data_min, venc_max)]
    propostos = {p.lancamento_id for f in faturas for p in f.propostas}
    pagamentos = [PagamentoSemFatura(int(r["id"]), str(r["data"]), str(r["descricao"]),
                                     int(r["valor_centavos"]))
                  for r in repo_lanc.pagamentos_fatura_sem_casamento(con, data_min)
                  if int(r["id"]) not in propostos]
    return Pendencias(faturas, pagamentos)


def detalhar_casadas(con: Any, fatura_ids: list[int]) -> list[FaturaCasada]:
    """Faturas casadas com o pagamento do banco; ids sem pagamento casado são ignorados."""
    saida: list[FaturaCasada] = []
    for fid in fatura_ids:
        fat = repo.obter(con, fid)
        if fat is None or fat["pagamento_lancamento_id"] is None:
            continue
        lanc = repo_lanc.obter(con, int(fat["pagamento_lancamento_id"]))
        conta = repo_contas.obter(con, int(fat["conta_id"]))
        if lanc is None or conta is None:
            continue
        saida.append(FaturaCasada(fid, str(conta["nome"]), str(fat["data_vencimento"]),
                                  str(lanc["data"]), int(lanc["valor_centavos"])))
    return saida


def situacao_pagamento(con: Any, fatura_id: int) -> Literal["casado", "escolher", "aguardando"]:
    """casado: pagamento já casado; escolher: há pagamento compatível; aguardando: nenhum."""
    fat = _fatura(con, fatura_id)
    if fat["pagamento_lancamento_id"] is not None:
        return "casado"
    return "escolher" if _propostas_da_tela(con, fatura_id) else "aguardando"
