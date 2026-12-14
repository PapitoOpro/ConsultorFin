"""Card "Até o fim do mês" da Início: saldo dia a dia de hoje ao último dia do mês corrente.

Mesma base de `projecao.projetar` (primeiro ponto): saldo atual das contas não-cartão mais os
pendentes (inclusive estimados e os de contas cartão) até o fim do mês; os vencidos caem em hoje.
"""
import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from app.dominio.dinheiro import formatar_brl, iso_para_br
from app.dominio.saldo import saldo_atual
from app.repo import contas, lancamentos

LIMITE_LISTA = 8


@dataclass(frozen=True)
class Previsto:
    data: date  # dia em que pesa no saldo (vencidos: hoje)
    vencimento: date  # data do lançamento
    descricao: str
    conta: str
    valor_centavos: int
    estimado: bool

    @property
    def vencido(self) -> bool:
        return self.vencimento < self.data


@dataclass(frozen=True)
class AteFimDoMes:
    hoje: date
    ultimo_dia: date
    saldo_hoje_centavos: int  # antes dos pendentes
    pontos: list[tuple[date, int]]  # saldo ao fim de cada dia, de hoje ao último dia
    previstos: list[Previsto]  # por dia e, no mesmo dia, maiores saídas primeiro

    @property
    def saldo_final_centavos(self) -> int:
        return self.pontos[-1][1]

    @property
    def primeiro_negativo(self) -> date | None:
        return next((d for d, s in self.pontos if s < 0), None)

    @property
    def menor(self) -> tuple[date, int]:
        return min(self.pontos, key=lambda p: p[1])

    def causa(self, dia: date) -> Previsto | None:
        """Maior saída prevista no dia (o que fez o saldo virar)."""
        return next((p for p in self.previstos if p.data == dia and p.valor_centavos < 0), None)


def calcular(con: Any, hoje: date) -> AteFimDoMes:
    ultimo = hoje.replace(day=calendar.monthrange(hoje.year, hoje.month)[1])
    nomes = {int(c["id"]): str(c["nome"]) for c in contas.listar(con)}
    saldo = sum(saldo_atual(con, c, hoje) for c in contas.ids_nao_cartao(con))
    previstos = sorted(
        (Previsto(max(date.fromisoformat(str(r["data"])), hoje), date.fromisoformat(str(r["data"])),
                  str(r["descricao"]), nomes.get(int(r["conta_id"]), ""), int(r["valor_centavos"]),
                  bool(r["estimado"]))
         for r in lancamentos.pendentes_ate(con, ultimo.isoformat())),
        key=lambda p: (p.data, p.valor_centavos))
    por_dia: dict[date, int] = {}
    for p in previstos:
        por_dia[p.data] = por_dia.get(p.data, 0) + p.valor_centavos
    pontos: list[tuple[date, int]] = []
    corrente, dia = saldo, hoje
    while dia <= ultimo:
        corrente += por_dia.get(dia, 0)
        pontos.append((dia, corrente))
        dia += timedelta(days=1)
    return AteFimDoMes(hoje, ultimo, saldo, pontos, previstos)


def _dia(d: date) -> str:
    return iso_para_br(d.isoformat())[:5]


def insight(a: AteFimDoMes) -> dict[str, str]:
    """Destaque (saldo no último dia), frase e tom, no formato de `insights`."""
    destaque = formatar_brl(a.saldo_final_centavos)
    fim = _dia(a.ultimo_dia)
    neg = a.primeiro_negativo
    if neg is not None:
        menor_dia, menor = a.menor
        if neg == a.hoje and a.saldo_hoje_centavos < 0:
            inicio = "O saldo já está negativo hoje"
        else:
            causa = a.causa(neg)
            quando = "hoje" if neg == a.hoje else f"em {_dia(neg)}"
            inicio = f"Fica negativo {quando}" + (
                f", quando vence {causa.descricao} ({formatar_brl(-causa.valor_centavos)})" if causa else "")
        return {"destaque": destaque, "tom": "ruim",
                "texto": f"{inicio}. O menor saldo é {formatar_brl(menor)} em {_dia(menor_dia)}."}
    if not a.previstos:
        return {"destaque": destaque, "tom": "neutro", "texto": f"Nada previsto até {fim}."}
    menor_dia, menor = a.menor
    return {"destaque": destaque, "tom": "bom",
            "texto": f"Fica positivo até {fim}; o menor saldo é {formatar_brl(menor)} em {_dia(menor_dia)}."}


def para_json(a: AteFimDoMes) -> dict[str, Any]:
    """Estrutura do card (centavos inteiros + textos já formatados)."""
    def item(p: Previsto) -> dict[str, Any]:
        return {"data": _dia(p.data), "vencimento": iso_para_br(p.vencimento.isoformat()),
                "vencido": p.vencido, "descricao": p.descricao, "conta": p.conta,
                "estimado": p.estimado, "valor_centavos": p.valor_centavos,
                "valor_fmt": formatar_brl(p.valor_centavos)}

    com_movimento = {p.data for p in a.previstos}
    return {
        "hoje": _dia(a.hoje), "ultimo_dia": _dia(a.ultimo_dia),
        "saldo_hoje_centavos": a.saldo_hoje_centavos, "saldo_hoje_fmt": formatar_brl(a.saldo_hoje_centavos),
        "saldo_final_centavos": a.saldo_final_centavos,
        "pontos": [{"rotulo": _dia(d), "valor_centavos": s, "valor_fmt": formatar_brl(s), "negativo": s < 0,
                    "movimento": d in com_movimento} for d, s in a.pontos],
        "previstos": [item(p) for p in a.previstos[:LIMITE_LISTA]],
        "restantes": max(len(a.previstos) - LIMITE_LISTA, 0),
        "insight": insight(a),
    }
