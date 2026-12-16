"""Layout "Recibo de Férias": blocos PROVENTOS (esquerda) | DESCONTOS (direita), cada linha com
rótulo e valor. Descontos extras (pensão, empréstimo...) podem vir na coluna da esquerda: a
natureza deles sai do fechamento com os totais impressos. Competência = mês do início do gozo;
data prevista do crédito = 2 dias antes do gozo (prazo legal de pagamento)."""

import re
from datetime import date, timedelta
from itertools import combinations

from app.importacao.fatura.modelo import valor_br_para_centavos
from app.importacao.holerite.leitor import (
    _COM_DIGITO, _DINHEIRO, _MSG_LAYOUT, _linhas, _normalizar, _tem, _texto,
)
from app.importacao.holerite.modelo import HoleriteLido, ItemHolerite, LayoutNaoSuportado
from app.importacao.holerite.texto import Palavra

_DATA = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")
_TOL_COLUNA = 15.0
_DIAS_ANTES_DO_GOZO = 2
_MAX_EXTRAS = 12  # limite da busca de subconjunto (2^12 combinações)
# Rótulos (normalizados, sem ":") que são sempre proventos.
_PROVENTOS = (
    "ferias", "1/3 das ferias", "abono de ferias", "1/3 do abono de ferias",
    "adicional do dobro das ferias", "1/3 do dobro das ferias", "salario familia",
    "1a parcela 13o salario",
)
_EMPRESA = re.compile(r"Recebi da firma (.+?),\s", re.IGNORECASE)


def cabecalho(linha: list[Palavra]) -> bool:
    return _tem(linha, "PROVENTOS", "DESCONTOS")


def eh_recibo_ferias(linhas: list[list[Palavra]]) -> bool:
    titulo = any(_normalizar(_texto(linha)) == "recibo de ferias" for linha in linhas)
    return titulo and any(cabecalho(linha) for linha in linhas)


def _rotulo(palavras: list[Palavra]) -> str:
    return " ".join(p.texto for p in palavras if not _DINHEIRO.match(p.texto)).rstrip(":").strip()


def _lado(palavras: list[Palavra]) -> tuple[str, int] | None:
    """(rótulo, valor) de um lado da linha; None sem valor ou com valor zero."""
    valores = [p for p in palavras if _DINHEIRO.match(p.texto)]
    if not valores:
        return None
    centavos = valor_br_para_centavos(valores[-1].texto)
    return (_rotulo(palavras), centavos) if centavos > 0 else None


def _divisa(linha_total: list[Palavra]) -> float:
    """Início da coluna da direita: o 2º "TOTAL" da linha de totais."""
    totais = [p for p in linha_total if p.texto == "TOTAL"]
    if len(totais) < 2:
        raise LayoutNaoSuportado(_MSG_LAYOUT)
    return totais[1].x0 - 3


def _conhecido(rotulo: str) -> bool:
    return " ".join(_normalizar(rotulo).split()) in _PROVENTOS


def _descontos_a_esquerda(esquerda: list[tuple[str, int]], soma_dir: int, total_prov: int,
                          total_desc: int) -> set[int]:
    """Índices dos itens da coluna da esquerda que são descontos: o menor subconjunto (de
    rótulos fora da lista de proventos) que fecha os dois totais impressos; vazio se nada fecha."""
    soma_esq = sum(v for _, v in esquerda)
    extras = [i for i, (r, _) in enumerate(esquerda) if not _conhecido(r)][:_MAX_EXTRAS]
    for n in range(len(extras) + 1):
        for grupo in combinations(extras, n):
            mover = sum(esquerda[i][1] for i in grupo)
            if soma_esq - mover == total_prov and soma_dir + mover == total_desc:
                return set(grupo)
    return set()


def _gozo(linhas: list[list[Palavra]]) -> date:
    """Início do gozo: a data logo abaixo do rótulo "De Gozo das Férias"."""
    for i, linha in enumerate(linhas[:-1]):
        idx = next((j for j, p in enumerate(linha) if p.texto == "Gozo"), None)
        if idx is None or idx == 0:
            continue
        x = linha[idx - 1].x0
        for p in linhas[i + 1]:
            m = _DATA.match(p.texto)
            if m and abs(p.x0 - x) <= _TOL_COLUNA:
                try:
                    return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
                except ValueError:
                    break
    raise LayoutNaoSuportado(_MSG_LAYOUT)


def _empresa(linhas: list[list[Palavra]]) -> str | None:
    m = _EMPRESA.search(" ".join(_texto(linha) for linha in linhas))
    if not m:
        return None
    limpo = " ".join(_COM_DIGITO.sub("", m.group(1)).split()).strip(" -/.,:")
    return limpo or None


def _valor_da_linha(linha: list[Palavra], minimo_x: float = 0.0) -> int | None:
    din = [p for p in linha if _DINHEIRO.match(p.texto) and p.x0 >= minimo_x]
    return valor_br_para_centavos(din[-1].texto) if din else None


def interpretar_recibo_ferias(palavras: list[Palavra]) -> HoleriteLido:
    linhas = _linhas([p for p in palavras if p.texto.strip()])
    idx_cab = next((i for i, linha in enumerate(linhas) if cabecalho(linha)), None)
    if idx_cab is None:
        raise LayoutNaoSuportado(_MSG_LAYOUT)
    idx_total = next((i for i in range(idx_cab + 1, len(linhas))
                      if _tem(linhas[i], "TOTAL", "DOS", "PROVENTOS:")), None)
    idx_liq = next((i for i in range(idx_cab + 1, len(linhas))
                    if _tem(linhas[i], "TOTAL", "LIQUIDO:")), None)
    if idx_total is None or idx_liq is None:
        raise LayoutNaoSuportado(_MSG_LAYOUT)
    divisa = _divisa(linhas[idx_total])

    esquerda: list[tuple[str, int]] = []
    direita: list[tuple[str, int]] = []
    for linha in linhas[idx_cab + 1:idx_total]:
        for lado, destino in (([p for p in linha if p.x0 < divisa], esquerda),
                              ([p for p in linha if p.x0 >= divisa], direita)):
            item = _lado(lado)
            if item is not None:
                destino.append(item)

    total_prov = _valor_da_linha([p for p in linhas[idx_total] if p.x0 < divisa])
    total_desc = _valor_da_linha(linhas[idx_total], divisa)
    liquido = _valor_da_linha(linhas[idx_liq])
    if total_prov is None or total_desc is None or liquido is None:
        raise LayoutNaoSuportado(_MSG_LAYOUT)

    descontos = _descontos_a_esquerda(esquerda, sum(v for _, v in direita), total_prov,
                                      total_desc)
    itens = [ItemHolerite(None, r, None, "desconto" if i in descontos else "provento", v)
             for i, (r, v) in enumerate(esquerda)]
    itens += [ItemHolerite(None, r, None, "desconto", v) for r, v in direita]

    gozo = _gozo(linhas[:idx_cab])
    lido = HoleriteLido(
        tipo="ferias", competencia=f"{gozo.year:04d}-{gozo.month:02d}",
        empresa=_empresa(linhas[idx_liq + 1:]),
        total_vencimentos_centavos=total_prov, total_descontos_centavos=total_desc,
        liquido_centavos=liquido, itens=itens,
        data_prevista=(gozo - timedelta(days=_DIAS_ANTES_DO_GOZO)).isoformat(),
    )
    if not itens:
        lido.avisos.append("Nenhum item de provento ou desconto foi encontrado.")
    if not lido.conferencia().confere:
        lido.avisos.append("A soma dos itens não confere com os totais impressos no holerite.")
    return lido
