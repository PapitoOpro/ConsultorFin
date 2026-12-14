"""Carteira na Hyperliquid (cripto): lê o retrato JSON gravado pelo coletor da VPS.

O app não chama a Hyperliquid. Um programa à parte (hyperliquid-screener, `carteira.py --json`),
agendado de hora em hora, grava o retrato num arquivo local; aqui só se lê e valida esse arquivo.
Valores em dólar (USDC), separados das finanças do dia a dia e dos investimentos da Clear.
"""
from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

VERSAO = 1
LIMITE_BYTES = 2 * 1024 * 1024
LIMITE_TEXTO = 40
# O coletor roda de hora em hora: passado disso, ele provavelmente parou.
TOLERANCIA_ATRASO = timedelta(hours=3)
BRASILIA = ZoneInfo("America/Sao_Paulo")
PERIODOS: tuple[tuple[str, str], ...] = (
    ("day", "Últimas 24 horas"), ("week", "Últimos 7 dias"),
    ("month", "Últimos 30 dias"), ("allTime", "Desde o início"),
)


class RetratoIlegivel(ValueError):
    """O arquivo existe, mas não é um retrato válido do coletor."""


@dataclass(frozen=True)
class Posicao:
    ativo: str
    lado: str
    tamanho: float
    valor: float
    entrada: float
    mark: float
    pnl: float
    roe_pct: float
    alavancagem: int
    tipo_margem: str
    liquidacao: float | None
    margem: float
    funding: float


@dataclass(frozen=True)
class Trade:
    ativo: str
    lado: str
    fechamento: datetime
    entrada: float | None
    saida: float | None
    variacao_pct: float | None
    taxas: float
    funding: float
    pnl_liquido: float


@dataclass(frozen=True)
class Estatisticas:
    total: int
    vencedores: int
    perdedores: int
    taxa_acerto: float
    liquido: float
    maior_ganho: float
    maior_perda: float
    payoff: float | None
    fator_lucro: float | None


@dataclass(frozen=True)
class Ativo:
    ativo: str
    total: int
    taxa_acerto: float
    liquido: float


@dataclass(frozen=True)
class Retrato:
    gerado_em: datetime  # em Brasília
    desatualizado: bool
    endereco_curto: str
    valor_total: float
    valor_perp: float
    sacavel: float
    margem_usada: float
    pnl_aberto: float
    taxas: float
    funding: float
    volume: float
    saldos_spot: list[tuple[str, float]]
    pnl_periodos: list[tuple[str, float]]  # (rótulo, valor) na ordem de PERIODOS
    historico: list[list[float]]  # [[ms, valor], ...] desde o início
    posicoes: list[Posicao]
    estatisticas: Estatisticas
    por_ativo: list[Ativo]
    trades: list[Trade]  # mais recentes primeiro
    trades_abertos: int


# ---------------------------------------------------------------- validação


def _num(d: dict[str, Any], chave: str, opcional: bool = False) -> float | None:
    v = d.get(chave)
    if v is None and opcional:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise RetratoIlegivel(f"campo numérico inválido: {chave}")
    return float(v)


def _f(d: dict[str, Any], chave: str) -> float:
    return _num(d, chave)  # type: ignore[return-value]


def _int(d: dict[str, Any], chave: str) -> int:
    v = d.get(chave)
    if isinstance(v, bool) or not isinstance(v, int):
        raise RetratoIlegivel(f"campo inteiro inválido: {chave}")
    return v


def _txt(d: dict[str, Any], chave: str) -> str:
    v = d.get(chave)
    if not isinstance(v, str) or not v or len(v) > LIMITE_TEXTO:
        raise RetratoIlegivel(f"campo de texto inválido: {chave}")
    return v


def _dict(v: Any, nome: str) -> dict[str, Any]:
    if not isinstance(v, dict):
        raise RetratoIlegivel(f"bloco inválido: {nome}")
    return v


def _lista(v: Any, nome: str) -> list[Any]:
    if not isinstance(v, list):
        raise RetratoIlegivel(f"lista inválida: {nome}")
    return v


def _lado(d: dict[str, Any]) -> str:
    lado = _txt(d, "lado")
    if lado not in ("long", "short"):
        raise RetratoIlegivel("lado inválido")
    return lado


def _de_ms(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).astimezone(BRASILIA)


def _posicao(d: Any) -> Posicao:
    d = _dict(d, "posicao")
    return Posicao(
        ativo=_txt(d, "ativo"), lado=_lado(d), tamanho=_f(d, "tamanho"), valor=_f(d, "valor"),
        entrada=_f(d, "entrada"), mark=_f(d, "mark"), pnl=_f(d, "pnl"), roe_pct=_f(d, "roe_pct"),
        alavancagem=_int(d, "alavancagem"), tipo_margem=_txt(d, "tipo_margem"),
        liquidacao=_num(d, "liquidacao", opcional=True), margem=_f(d, "margem"), funding=_f(d, "funding"))


def _trade(d: Any) -> Trade:
    d = _dict(d, "trade")
    return Trade(
        ativo=_txt(d, "ativo"), lado=_lado(d), fechamento=_de_ms(_int(d, "fechamento_ms")),
        entrada=_num(d, "entrada", opcional=True), saida=_num(d, "saida", opcional=True),
        variacao_pct=_num(d, "variacao_pct", opcional=True), taxas=_f(d, "taxas"),
        funding=_f(d, "funding"), pnl_liquido=_f(d, "pnl_liquido"))


def _historico(v: Any) -> list[list[float]]:
    pontos: list[list[float]] = []
    for p in _lista(v, "historico"):
        if (not isinstance(p, list) or len(p) != 2 or isinstance(p[0], bool) or not isinstance(p[0], int)
                or isinstance(p[1], bool) or not isinstance(p[1], (int, float)) or not math.isfinite(p[1])):
            raise RetratoIlegivel("ponto do histórico inválido")
        pontos.append([p[0], float(p[1])])
    return pontos


def montar(bruto: Any, agora: datetime) -> Retrato:
    """Valida o retrato do coletor e monta o que a tela mostra. `agora` com fuso."""
    d = _dict(bruto, "retrato")
    if d.get("versao") != VERSAO:
        raise RetratoIlegivel("versão do retrato não suportada")
    try:
        gerado = datetime.fromisoformat(_txt(d, "gerado_em"))
    except ValueError as exc:
        raise RetratoIlegivel("data do retrato inválida") from exc
    if gerado.tzinfo is None:
        raise RetratoIlegivel("data do retrato sem fuso")
    e = _dict(d.get("estatisticas"), "estatisticas")
    periodos = _dict(d.get("pnl_periodos"), "pnl_periodos")
    historico = _dict(d.get("historico"), "historico")
    spot = [_dict(s, "saldo spot") for s in _lista(d.get("saldos_spot"), "saldos_spot")]
    return Retrato(
        gerado_em=gerado.astimezone(BRASILIA),
        desatualizado=agora - gerado > TOLERANCIA_ATRASO,
        endereco_curto=_txt(d, "endereco_curto"),
        valor_total=_f(d, "valor_total"), valor_perp=_f(d, "valor_perp"), sacavel=_f(d, "sacavel"),
        margem_usada=_f(d, "margem_usada"), pnl_aberto=_f(d, "pnl_aberto"),
        taxas=_f(d, "taxas"), funding=_f(d, "funding"), volume=_f(d, "volume"),
        saldos_spot=[(_txt(s, "ativo"), _f(s, "total")) for s in spot],
        pnl_periodos=[(rotulo, _num(periodos, chave, opcional=True) or 0.0) for chave, rotulo in PERIODOS],
        historico=_historico(historico.get("allTime", [])),
        posicoes=[_posicao(p) for p in _lista(d.get("posicoes"), "posicoes")],
        estatisticas=Estatisticas(
            total=_int(e, "total"), vencedores=_int(e, "vencedores"), perdedores=_int(e, "perdedores"),
            taxa_acerto=_f(e, "taxa_acerto"), liquido=_f(e, "liquido"), maior_ganho=_f(e, "maior_ganho"),
            maior_perda=_f(e, "maior_perda"), payoff=_num(e, "payoff", opcional=True),
            fator_lucro=_num(e, "fator_lucro", opcional=True)),
        por_ativo=[
            Ativo(ativo=_txt(a, "ativo"), total=_int(a, "total"), taxa_acerto=_f(a, "taxa_acerto"),
                  liquido=_f(a, "liquido"))
            for a in (_dict(x, "por_ativo") for x in _lista(d.get("por_ativo"), "por_ativo"))
        ],
        trades=[_trade(t) for t in reversed(_lista(d.get("trades"), "trades"))],
        trades_abertos=_int(d, "trades_abertos"),
    )


def ler(caminho: Path, agora: datetime | None = None) -> Retrato | None:
    """Retrato atual, ou None se o coletor ainda não gravou nada. RetratoIlegivel se o arquivo não presta."""
    agora = agora or datetime.now(timezone.utc)
    try:
        tamanho = caminho.stat().st_size
    except FileNotFoundError:
        return None
    if tamanho > LIMITE_BYTES:
        raise RetratoIlegivel("retrato grande demais")
    try:
        bruto = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RetratoIlegivel("arquivo do retrato ilegível") from exc
    return montar(bruto, agora)


def historico_json(r: Retrato) -> str:
    return json.dumps(r.historico, separators=(",", ":"))


# ---------------------------------------------------------------- formatação


def formatar_usd(valor: float | None, sinal: bool = False, casas: int = 2) -> str:
    """'US$ 1.234,56'; negativo vira '- US$ 1.234,56'; com sinal, positivo vira '+ US$ ...'."""
    if valor is None:
        return "-"
    texto = f"{abs(valor):,.{casas}f}".replace(",", "#").replace(".", ",").replace("#", ".")
    prefixo = "- " if valor < 0 and round(abs(valor), casas) else "+ " if sinal and round(valor, casas) > 0 else ""
    return f"{prefixo}US$ {texto}"


def formatar_preco(valor: float | None) -> str:
    """Preço de cripto: mais casas quando o valor é pequeno (ex.: 0,0001234)."""
    if valor is None:
        return "-"
    a = abs(valor)
    casas = 2 if a >= 100 else 4 if a >= 1 else 6 if a >= 0.01 else 8
    return formatar_usd(valor, casas=casas)
