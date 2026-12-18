"""Investimentos (corretora): classificação, importação sem duplicar e resumo mensal.

Módulo independente: não toca em contas, lançamentos, saldo, projeção nem gastos. Valores em
centavos. A evolução é a custo (soma das notas de bolsa), nunca a preço de mercado."""
import hashlib
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.db import sem_acento
from app.dominio.dinheiro import formatar_brl
from app.importacao.b3_movimentacao import MovimentacaoB3, MovimentoB3
from app.importacao.clear import ExtratoClear, LinhaClear
from app.repo import inv_notas as repo_notas
from app.repo import investimentos as repo

CATEGORIAS: dict[str, str] = {
    "aporte": "Aporte", "resgate": "Resgate", "day_trade": "Resultado day-trade",
    "custos": "Custos e impostos", "ativos": "Compra/venda de ativos (a custo)",
    "proventos": "Proventos", "outros": "Outros",
}


# Dinheiro que entra ou sai da conta da corretora: é aporte ou resgate, nunca ganho.
_MOVIMENTO_DE_CAIXA = re.compile(r"transferencia|\b(pix|ted|doc|deposito|retirada|saque)\b")


def classificar(descricao: str, valor_centavos: int) -> str:
    d = sem_acento(descricao)
    if _MOVIMENTO_DE_CAIXA.search(d):
        return "aporte" if valor_centavos > 0 else "resgate"
    if "ajuste day-trade" in d:
        return "day_trade"
    if "irrf" in d or "liquido das operacoes" in d or "multa" in d:
        return "custos"  # multa por saldo devedor e o PIS/COFINS sobre ela também são custo
    if "operacoes em bolsa" in d or "estorno debito compras" in d:
        return "ativos"
    if "rendimentos de clientes" in d or "dividendo" in d or "jscp" in d:
        return "proventos"
    return "outros"


def _chave(conta: str, l: LinhaClear, ocorrencia: int) -> str:
    bruto = "|".join((conta, l.data, l.data_liquidacao, l.descricao, str(l.valor_centavos),
                      str(l.saldo_centavos), str(ocorrencia)))
    return hashlib.sha256(bruto.encode("utf-8")).hexdigest()


def divergencia_de_saldo(extrato: ExtratoClear) -> str | None:
    """Data (AAAA-MM-DD) da primeira linha cujo saldo não bate com o anterior + valor."""
    ls = extrato.linhas
    for ant, atual in zip(ls, ls[1:]):
        if atual.saldo_centavos != ant.saldo_centavos + atual.valor_centavos:
            return atual.data
    return None


@dataclass(frozen=True)
class ResultadoImportacao:
    lidos: int
    novos: int
    ignorados: int
    periodo_inicio: str
    periodo_fim: str
    aviso: str | None


def importar_extrato(con: sqlite3.Connection, extrato: ExtratoClear, arquivo_nome: str,
                     agora: datetime) -> ResultadoImportacao:
    """Grava as linhas novas (reimportar período sobreposto não duplica). Sem commit."""
    ls = extrato.linhas
    ini, fim = ls[0].data, ls[-1].data
    imp = repo.criar_importacao(
        con, arquivo_nome=arquivo_nome[:200], conta_corretora=extrato.conta, periodo_inicio=ini,
        periodo_fim=fim, total_lidos=len(ls), total_novos=0, criado_em=agora.isoformat())
    vistas: Counter[tuple[str, ...]] = Counter()
    novos = 0
    for ordem, l in enumerate(ls):
        id_ = (l.data, l.data_liquidacao, l.descricao, str(l.valor_centavos), str(l.saldo_centavos))
        vistas[id_] += 1
        if repo.inserir_lancamento(
                con, conta_corretora=extrato.conta, data=l.data, data_liquidacao=l.data_liquidacao,
                descricao=l.descricao, valor_centavos=l.valor_centavos, saldo_centavos=l.saldo_centavos,
                categoria=classificar(l.descricao, l.valor_centavos), ordem=ordem,
                chave=_chave(extrato.conta, l, vistas[id_]), importacao_id=imp):
            novos += 1
    repo.atualizar_total_novos(con, imp, novos)
    aviso = None
    if (d := divergencia_de_saldo(extrato)) is not None:
        aviso = (f"Importado, mas o saldo do arquivo não bate com os valores a partir de "
                 f"{d[8:]}/{d[5:7]}/{d[:4]}.")
    elif (extrato.saldo_informado_centavos is not None
          and extrato.saldo_informado_centavos != ls[-1].saldo_centavos):
        aviso = "Importado, mas o saldo final não bate com o saldo total informado no arquivo."
    return ResultadoImportacao(len(ls), novos, len(ls) - novos, ini, fim, aviso)


@dataclass
class MesInv:
    mes: str  # AAAA-MM
    aportes: int = 0
    resgates: int = 0
    day_trade_bruto: int = 0
    irrf: int = 0     # imposto retido no day-trade (negativo)
    taxas: int = 0    # corretagem, emolumentos e demais custos das operações (negativo)
    proventos: int = 0
    ativos: int = 0   # soma com sinal (compra = negativo)
    outros: int = 0
    saldo_caixa: int = 0
    # acumulados até o fim do mês
    aportes_liquidos_acum: int = 0
    aplicado_acum: int = 0       # valor aplicado em ativos, a custo (positivo)
    resultado_acum: int = 0      # day-trade líquido + proventos + outros

    @property
    def custos(self) -> int:
        return self.irrf + self.taxas

    @property
    def day_trade_liquido(self) -> int:
        return self.day_trade_bruto + self.custos

    @property
    def aportes_liquidos(self) -> int:
        return self.aportes + self.resgates


@dataclass
class ResumoInvestimentos:
    meses: list[MesInv] = field(default_factory=list)  # cronológico
    saldo_caixa: int = 0
    ultima_data: str | None = None

    @property
    def vazio(self) -> bool:
        return not self.meses


def agregar(linhas: list[Any]) -> ResumoInvestimentos:
    """`linhas`: registros com data, categoria, valor_centavos e saldo_centavos, em ordem cronológica."""
    if not linhas:
        return ResumoInvestimentos()
    por_mes: dict[str, MesInv] = {}
    for l in linhas:
        m = por_mes.setdefault(l["data"][:7], MesInv(mes=l["data"][:7]))
        v, cat = int(l["valor_centavos"]), l["categoria"]
        if cat == "aporte":
            m.aportes += v
        elif cat == "resgate":
            m.resgates += v
        elif cat == "day_trade":
            m.day_trade_bruto += v
        elif cat == "custos":
            if "irrf" in sem_acento(l["descricao"] if "descricao" in l.keys() else ""):
                m.irrf += v
            else:
                m.taxas += v
        elif cat == "proventos":
            m.proventos += v
        elif cat == "ativos":
            m.ativos += v
        else:
            m.outros += v
        m.saldo_caixa = int(l["saldo_centavos"])
    meses = [por_mes[k] for k in sorted(por_mes)]
    aport = aplic = result = 0
    for m in meses:
        aport += m.aportes_liquidos
        aplic += -m.ativos
        result += m.day_trade_liquido + m.proventos + m.outros
        m.aportes_liquidos_acum, m.aplicado_acum, m.resultado_acum = aport, aplic, result
    return ResumoInvestimentos(meses=meses, saldo_caixa=int(linhas[-1]["saldo_centavos"]),
                               ultima_data=linhas[-1]["data"])


def linhas_com_notas(con: sqlite3.Connection) -> tuple[list[dict[str, Any]], list[str]]:
    """Linhas do extrato mais o day-trade das notas de negociação cujo pregão o extrato ainda não
    liquidou (o extrato chega 1 dia útil depois). Quando o extrato cobre o dia, a nota deixa de
    contar (nunca soma duas vezes). Nota que liquida até a última liquidação do extrato caiu numa
    lacuna entre extratos: entra nos totais, mas o saldo já a inclui (não é pendente).
    Devolve (linhas cronológicas, datas das notas ainda não liquidadas)."""
    reais = [dict(r) for r in repo.todos(con)]
    ultima_liq = max((str(l["data_liquidacao"]) for l in reais), default=None)

    def pendente(n: Any) -> bool:
        if ultima_liq is None:
            return True
        if n["data_liquidacao"]:
            return str(n["data_liquidacao"]) > ultima_liq
        return str(n["data"]) >= ultima_liq  # nota antiga sem liquidação: liquida no dia útil seguinte

    cobertos_bmf = {l["data"] for l in reais if l["categoria"] == "day_trade"}
    cobertos_bov = {l["data"] for l in reais
                    if l["categoria"] == "ativos" and "operacoes em bolsa" in sem_acento(l["descricao"])}
    extras: list[dict[str, Any]] = []
    provisorios: list[str] = []
    for n in repo_notas.listar(con, limite=1000):
        bovespa = n["tipo"] == "bovespa"
        if n["data"] in (cobertos_bov if bovespa else cobertos_bmf):
            continue
        aberta = pendente(n)
        if aberta:
            provisorios.append(str(n["data"]))
        saldo =next((int(l["saldo_centavos"]) for l in reversed(reais) if l["data"] <= n["data"]),
                     0)  # o caixa real não muda: a nota ainda não liquidou
        for cat, desc, v in (("ativos", "Operações em bolsa (nota de negociação)",
                              n["operacoes_centavos"] if bovespa else 0),
                             ("day_trade", "Ajuste day-trade (nota de negociação)", n["ajuste_day_trade_centavos"]),
                             ("custos", "IRRF day-trade (nota de negociação)", n["irrf_centavos"]),
                             ("custos", "Custos operacionais (nota de negociação)", n["custos_centavos"])):
            if int(v):
                extras.append({"data": n["data"], "categoria": cat, "descricao": desc,
                               "valor_centavos": int(v), "saldo_centavos": saldo, "ordem": 10**6,
                               "pendente": aberta, "mercado": n["tipo"]})
    return (sorted(reais + extras, key=lambda l: (l["data"], l["ordem"])),
            sorted(dict.fromkeys(provisorios)))


def resumo(con: sqlite3.Connection) -> ResumoInvestimentos:
    linhas, _ = linhas_com_notas(con)
    r = agregar(linhas)
    real = agregar(repo.todos(con))  # caixa e "até" refletem só o extrato
    r.saldo_caixa, r.ultima_data = real.saldo_caixa, real.ultima_data
    return r


def mes_padrao(r: ResumoInvestimentos, pedido: str | None) -> str | None:
    if pedido in {m.mes for m in r.meses}:
        return pedido
    return r.meses[-1].mes if r.meses else None


def _din(campo: str, centavos: int) -> dict[str, Any]:
    return {f"{campo}_centavos": centavos, campo: formatar_brl(centavos)}


def mes_json(m: MesInv) -> dict[str, Any]:
    return {"mes": m.mes, **_din("resultado_mes", m.day_trade_liquido + m.proventos + m.outros), **_din("aportes", m.aportes), **_din("resgates", m.resgates),
            **_din("day_trade_bruto", m.day_trade_bruto), **_din("custos", m.custos),
            **_din("irrf", m.irrf), **_din("taxas", m.taxas),
            **_din("day_trade_liquido", m.day_trade_liquido), **_din("proventos", m.proventos),
            **_din("aplicado_acum", m.aplicado_acum),
            **_din("aportes_liquidos_acum", m.aportes_liquidos_acum),
            **_din("resultado_acum", m.resultado_acum), **_din("saldo_caixa", m.saldo_caixa)}


@dataclass(frozen=True)
class ResultadoPosicao:
    data: str
    ativos: int
    total_centavos: int


def importar_posicao(con: sqlite3.Connection, posicao: Any, agora: datetime) -> ResultadoPosicao:
    """Grava o retrato da carteira (mesma data e conta: substitui). Sem commit."""
    data = posicao.data or agora.date().isoformat()
    repo.substituir_posicao(
        con, data=data, conta_corretora=posicao.conta, criado_em=agora.isoformat(),
        ativos=[(a.codigo, a.produto, a.classe, a.quantidade, a.preco_centavos, a.valor_centavos)
                for a in posicao.ativos])
    return ResultadoPosicao(data, len(posicao.ativos), sum(a.valor_centavos for a in posicao.ativos))


# Movimentações da B3 que mudam a quantidade em custódia. As demais (exceto proventos) ficam
# guardadas, mas não mexem na carteira até serem conferidas com um arquivo real.
TIPOS_QUANTIDADE = frozenset({"transferencia - liquidacao", "transferencia", "desdobro",
                              "bonificacao em ativos", "fracao em ativos"})
TIPOS_PROVENTO = frozenset({"rendimento", "dividendo", "juros sobre capital proprio"})
_CODIGO_B3 = re.compile(r"[A-Z]{4}\d{1,2}")


@dataclass(frozen=True)
class ResultadoMovimentacao:
    lidos: int
    novos: int
    futuros: int  # contratos futuros ignorados (o day-trade vem das notas e do extrato)
    periodo_inicio: str
    periodo_fim: str
    proventos_centavos: int  # dos movimentos novos; o dinheiro já entra pelo extrato da Clear
    nao_aplicados: list[str]  # tipos guardados que não mudam a carteira


def _chave_mov(m: MovimentoB3, ocorrencia: int) -> str:
    bruto = "|".join((m.data, str(int(m.entrada)), m.tipo, m.codigo, m.instituicao, repr(m.quantidade),
                      str(m.preco_centavos), str(m.valor_centavos), str(ocorrencia)))
    return hashlib.sha256(bruto.encode("utf-8")).hexdigest()


def importar_movimentacao(con: sqlite3.Connection, mov: MovimentacaoB3, agora: datetime
                          ) -> ResultadoMovimentacao:
    """Grava os movimentos novos (reimportar período sobreposto não duplica). Sem commit."""
    vistas: Counter[str] = Counter()
    novos = futuros = proventos = 0
    nao_aplicados: set[str] = set()
    for m in reversed(mov.movimentos):  # o arquivo vem do mais recente para o mais antigo
        if m.futuro:
            futuros += 1
            continue
        ocorrencia = _chave_mov(m, 0)
        vistas[ocorrencia] += 1
        if not repo.inserir_movimentacao(
                con, data=m.data, entrada=m.entrada, tipo=m.tipo, codigo=m.codigo, produto=m.produto,
                instituicao=m.instituicao, quantidade=m.quantidade, preco_centavos=m.preco_centavos,
                valor_centavos=m.valor_centavos, chave=_chave_mov(m, vistas[ocorrencia]),
                criado_em=agora.isoformat()):
            continue
        novos += 1
        tipo = sem_acento(m.tipo)
        if tipo in TIPOS_PROVENTO:
            proventos += m.valor_centavos or 0
        elif tipo not in TIPOS_QUANTIDADE:
            nao_aplicados.add(m.tipo)
    datas = [m.data for m in mov.movimentos]
    return ResultadoMovimentacao(len(datas), novos, futuros, min(datas), max(datas), proventos,
                                 sorted(nao_aplicados))


@dataclass(frozen=True)
class Divergencia:
    data: str  # liquidação
    codigo: str
    clear: float  # quantidade líquida pelas notas da Clear
    b3: float  # quantidade líquida pela movimentação da B3


@dataclass(frozen=True)
class Carteira:
    data: str | None  # data da posição B3 de base; None se não houver posição
    ativos: list[Any]
    total_centavos: int
    b3_ate: str | None = None  # movimentação da B3 importada até esta data
    divergencias: list[Divergencia] = field(default_factory=list)
    so_clear: list[str] = field(default_factory=list)  # liquidações vindas só das notas (B3 ainda sem)

    @property
    def confere(self) -> bool:
        return not self.divergencias


def _valor(quantidade: float, preco_centavos: int) -> int:
    return int((Decimal(str(quantidade)) * preco_centavos).to_integral_value(ROUND_HALF_UP))


class _Montagem:
    """Acumula quantidade e o preço mais recente por ativo."""

    def __init__(self, con: sqlite3.Connection, base: list[Any], data: str | None) -> None:
        self.con = con
        self.ativos: dict[str, dict[str, Any]] = {
            l["codigo"]: {"codigo": l["codigo"], "produto": l["produto"], "classe": l["classe"],
                          "quantidade": float(l["quantidade"]), "preco_centavos": int(l["preco_centavos"]),
                          "preco_data": data or "", "valor_centavos": int(l["valor_centavos"]),
                          "mudou": False} for l in base}

    def ativo(self, codigo: str, produto: str) -> dict[str, Any]:
        return self.ativos.setdefault(codigo, {
            "codigo": codigo, "produto": produto, "quantidade": 0.0, "preco_centavos": 0, "preco_data": "",
            "classe": repo.classe_conhecida(self.con, codigo) or "", "valor_centavos": 0})

    def somar(self, codigo: str, produto: str, delta: float) -> None:
        if delta:
            a = self.ativo(codigo, produto)
            a["quantidade"] += delta
            a["mudou"] = True

    def preco(self, codigo: str, data: str, centavos: int | None, empate_vence: bool) -> None:
        a = self.ativos.get(codigo)
        if a is None or centavos is None:
            return
        if data > a["preco_data"] or (empate_vence and data == a["preco_data"]):
            a["preco_centavos"], a["preco_data"], a["mudou"] = int(centavos), data, True

    def lista(self) -> list[dict[str, Any]]:
        saida: list[dict[str, Any]] = []
        for a in self.ativos.values():
            q = round(a["quantidade"], 8)
            if q <= 0:
                continue
            valor = _valor(q, a["preco_centavos"]) if a["mudou"] else a["valor_centavos"]
            saida.append({k: v for k, v in a.items() if k != "mudou"} | {"quantidade": q, "valor_centavos": valor})
        saida.sort(key=lambda a: (-a["valor_centavos"], a["codigo"]))
        return saida


# Marcas que a nota da Clear cola no nome do título (observação, day-trade, ex-direitos).
_MARCAS_NOTA = frozenset({"@", "#", "@#", "D", "D#", "ER", "EJ", "ED", "EDJ", "EB", "ES", "EX", "EG", "EC",
                          "EDR", "ERJ", "EJS", "EBR"})
_DIGITO_CLASSE = {"ON": "3", "PN": "4", "PNA": "5", "PNB": "6", "UNT": "11", "CI": "11"}


def nome_da_nota(especificacao: str) -> str:
    """Nome do título como a nota traz, sem as marcas: 'ITAUSA PN EJ N1 @' -> 'ITAUSA PN N1'."""
    toks = especificacao.upper().split()
    if not toks or _CODIGO_B3.fullmatch(toks[0]):
        return toks[0] if toks else ""
    return " ".join([toks[0]] + [t for t in toks[1:] if t not in _MARCAS_NOTA])


def _pelo_nome(nome: str, produtos: dict[str, str]) -> str | None:
    """Código pelo nome: 1ª palavra do nome no produto da B3 e dígito da classe (ON=3, PN=4, CI=11)."""
    toks = nome.split()
    digito = next((_DIGITO_CLASSE[t] for t in toks[1:] if t in _DIGITO_CLASSE), None)
    if digito is None:
        return None
    raiz = sem_acento(toks[0]).upper()
    achados = {c for c, p in produtos.items()
               if c[4:] == digito and raiz in sem_acento(p.split(" - ", 1)[-1]).upper().replace(".", " ").split()}
    return next(iter(achados)) if len(achados) == 1 else None


def apelidos_das_notas(clear: dict[tuple[str, str], float], b3: dict[tuple[str, str], float],
                       produtos: dict[str, str]) -> dict[str, str]:
    """Nome da nota -> código B3. Primeiro pelas liquidações que as duas fontes cobrem (mesma data e
    mesma quantidade, sem ambiguidade); o que sobrar, pelo nome e classe."""
    mapa: dict[str, str] = {}
    for liq in sorted({l for l, _ in clear} & {l for l, _ in b3}):
        nomes = {n: q for (l, n), q in clear.items() if l == liq and not _CODIGO_B3.fullmatch(n)}
        explicados = {n for (l, n) in clear if l == liq and _CODIGO_B3.fullmatch(n)}
        livres = {c: q for (l, c), q in b3.items() if l == liq and c not in explicados}
        for nome, q in nomes.items():
            if nome in mapa or not q:
                continue
            cands = [c for c, qb in livres.items() if abs(qb - q) < 1e-9 and c not in mapa.values()]
            outros = [n for n, qn in nomes.items() if n != nome and abs(qn - q) < 1e-9]
            if len(cands) == 1 and not outros:
                mapa[nome] = cands[0]
    for nome in {n for _, n in clear if not _CODIGO_B3.fullmatch(n) and n not in mapa}:
        if (c := _pelo_nome(nome, produtos)) is not None:
            mapa[nome] = c
    return mapa


def carteira_atual(con: sqlite3.Connection) -> Carteira | None:
    """Última posição da B3 mais o que liquidou (ou vai liquidar) a partir da data dela.

    A posição baixada no dia D traz a custódia antes das liquidações de D (conferido com arquivos
    reais). Por data de liquidação: até onde a movimentação da B3 vai, ela é a fonte e as notas da
    Clear são conferidas contra ela; depois disso, valem os negócios das notas (chegam no pregão)."""
    base = repo.ultima_posicao(con)
    data = str(base[0]["data"]) if base else None
    b3_ate = repo.ultima_data_movimentacao(con)
    todos_movs = [m for m in repo.movimentacoes_desde(con, None) if sem_acento(m["tipo"]) in TIPOS_QUANTIDADE]
    todos_neg = [n for n in repo_notas.negocios_bovespa(con, None) if nome_da_nota(n["codigo"])]
    movs = [m for m in todos_movs if data is None or m["data"] >= data]
    negocios = [n for n in todos_neg if data is None or n["liquidacao"] >= data]
    if not movs and not negocios:
        return None if not base else Carteira(data, base, sum(int(l["valor_centavos"]) for l in base))

    def liquidacoes_b3(lista: list[Any]) -> dict[tuple[str, str], float]:
        saida: dict[tuple[str, str], float] = {}
        for m in lista:
            if sem_acento(m["tipo"]) == "transferencia - liquidacao":
                k = (m["data"], m["codigo"])
                saida[k] = saida.get(k, 0.0) + float(m["quantidade"]) * (1 if m["entrada"] else -1)
        return saida

    def liquidacoes_clear(lista: list[Any], mapa: dict[str, str]) -> dict[tuple[str, str], float]:
        saida: dict[tuple[str, str], float] = {}
        for n in lista:
            nome = nome_da_nota(n["codigo"])
            k = (n["liquidacao"], mapa.get(nome, nome))
            saida[k] = saida.get(k, 0.0) + int(n["quantidade"]) * (1 if n["lado"] == "C" else -1)
        return saida

    mapa = apelidos_das_notas(liquidacoes_clear(todos_neg, {}), liquidacoes_b3(todos_movs),
                              repo.produtos_conhecidos(con))
    b3, clear = liquidacoes_b3(movs), liquidacoes_clear(negocios, mapa)
    m_ = _Montagem(con, base, data)
    for m in movs:
        m_.ativo(m["codigo"], m["produto"])
        if sem_acento(m["tipo"]) != "transferencia - liquidacao":
            m_.somar(m["codigo"], m["produto"], float(m["quantidade"]) * (1 if m["entrada"] else -1))
        m_.preco(m["codigo"], m["data"], m["preco_centavos"], empate_vence=False)
    for (liq, codigo), q in b3.items():
        m_.somar(codigo, codigo, q)
    so_clear: set[str] = set()
    for (liq, codigo), q in sorted(clear.items()):
        if b3_ate is None or liq > b3_ate:
            m_.somar(codigo, codigo, q)
            if q:  # day-trade que zera no dia não muda a carteira
                so_clear.add(liq)
    divergencias: list[Divergencia] = []
    if b3_ate is not None:
        for liq in sorted({l for l, _ in clear if l <= b3_ate}):
            codigos = {c for l, c in clear if l == liq} | {c for l, c in b3 if l == liq}
            if any(not _CODIGO_B3.fullmatch(c) for c in codigos):
                continue  # nome sem código conhecido: não dá para conferir esse dia
            for codigo in sorted(codigos):
                qc, qb = clear.get((liq, codigo), 0.0), b3.get((liq, codigo), 0.0)
                if abs(qc - qb) > 1e-9:
                    divergencias.append(Divergencia(liq, codigo, qc, qb))
    for n in negocios:
        nome = nome_da_nota(n["codigo"])
        codigo = mapa.get(nome, nome)
        m_.ativo(codigo, codigo)
        m_.preco(codigo, n["pregao"], int(n["preco_centavos"]), empate_vence=True)
    ativos = m_.lista()
    return Carteira(data, ativos, sum(a["valor_centavos"] for a in ativos), b3_ate, divergencias,
                    sorted(so_clear))


def carteira_json(c: Carteira) -> dict[str, Any]:
    return {"data": c.data, "b3_ate": c.b3_ate, "confere_com_b3": c.confere,
            "liquidacoes_so_pela_clear": c.so_clear,
            "divergencias": [{"liquidacao": d.data, "codigo": d.codigo, "clear": d.clear, "b3": d.b3}
                             for d in c.divergencias],
            "ativos": [
        {"codigo": l["codigo"], "produto": l["produto"], "classe": l["classe"],
         "quantidade": l["quantidade"], **_din("preco", int(l["preco_centavos"])),
         **_din("valor", int(l["valor_centavos"]))} for l in c.ativos],
        **_din("total", c.total_centavos)}


@dataclass(frozen=True)
class Patrimonio:
    caixa: int  # saldo do extrato + notas ainda não liquidadas
    carteira: int
    carteira_a_custo: bool  # sem posição B3: a carteira entra pelo valor aplicado
    aportado: int  # saldo antes da 1ª linha do extrato + aportes − resgates
    day_trade_bruto: int
    taxas_impostos: int
    proventos: int
    variacao_ativos: int  # carteira − aplicado a custo
    outros: int
    caixa_ate: str | None

    @property
    def total(self) -> int:
        return self.caixa + self.carteira

    @property
    def ganho(self) -> int:
        return self.total - self.aportado

    @property
    def ganho_pct(self) -> float | None:
        return None if self.aportado <= 0 else round(100 * self.ganho / self.aportado, 1)


def patrimonio(con: sqlite3.Connection, carteira: Carteira | None) -> Patrimonio | None:
    reais = repo.todos(con)
    if not reais and carteira is None:
        return None
    linhas, _ = linhas_com_notas(con)
    r = agregar(linhas)
    inicial = int(reais[0]["saldo_centavos"]) - int(reais[0]["valor_centavos"]) if reais else 0
    saldo = int(reais[-1]["saldo_centavos"]) if reais else 0
    provisorio = sum(int(l["valor_centavos"]) for l in linhas if l.get("pendente"))
    aplicado = -sum(m.ativos for m in r.meses)
    valor_carteira = aplicado if carteira is None else carteira.total_centavos
    return Patrimonio(
        caixa=saldo + provisorio, carteira=valor_carteira, carteira_a_custo=carteira is None,
        aportado=inicial + sum(m.aportes_liquidos for m in r.meses),
        day_trade_bruto=sum(m.day_trade_bruto for m in r.meses),
        taxas_impostos=sum(m.custos for m in r.meses), proventos=sum(m.proventos for m in r.meses),
        variacao_ativos=valor_carteira - aplicado, outros=sum(m.outros for m in r.meses),
        caixa_ate=str(reais[-1]["data"]) if reais else None)


def patrimonio_json(p: Patrimonio) -> dict[str, Any]:
    return {**_din("patrimonio", p.total), **_din("caixa", p.caixa), **_din("carteira", p.carteira),
            "carteira_a_custo": p.carteira_a_custo, **_din("aportado", p.aportado),
            **_din("ganho", p.ganho), "ganho_pct": p.ganho_pct,
            **_din("day_trade_bruto", p.day_trade_bruto), **_din("taxas_impostos", p.taxas_impostos),
            **_din("proventos", p.proventos), **_din("variacao_ativos", p.variacao_ativos),
            **_din("outros", p.outros), "caixa_ate": p.caixa_ate}


@dataclass(frozen=True)
class DiaDayTrade:
    data: str
    liquido_centavos: int


@dataclass(frozen=True)
class Drawdown:
    centavos: int  # maior queda do acumulado a partir de um pico (positivo)
    pico: str      # dia do pico; "" se a queda vem desde o início
    fundo: str     # dia do fundo


@dataclass(frozen=True)
class EstatisticaDayTrade:
    dias: list[DiaDayTrade]
    positivos: int
    negativos: int
    melhor: DiaDayTrade | None
    pior: DiaDayTrade | None
    total_centavos: int

    @property
    def taxa_acerto(self) -> int | None:
        operados = self.positivos + self.negativos
        return None if operados == 0 else round(100 * self.positivos / operados)

    @property
    def ganhos_centavos(self) -> int:
        return sum(d.liquido_centavos for d in self.dias if d.liquido_centavos > 0)

    @property
    def perdas_centavos(self) -> int:
        return sum(d.liquido_centavos for d in self.dias if d.liquido_centavos < 0)

    @property
    def profit_factor(self) -> float | None:
        """Soma dos dias ganhos / soma dos dias perdidos (acima de 1: ganha mais do que perde)."""
        return None if not self.perdas_centavos else round(self.ganhos_centavos / -self.perdas_centavos, 2)

    @property
    def ganho_medio_centavos(self) -> int | None:
        return None if not self.positivos else round(self.ganhos_centavos / self.positivos)

    @property
    def perda_media_centavos(self) -> int | None:
        return None if not self.negativos else round(self.perdas_centavos / self.negativos)

    @property
    def payoff(self) -> float | None:
        """Ganho médio do dia positivo / perda média do dia negativo."""
        g, p = self.ganho_medio_centavos, self.perda_media_centavos
        return None if g is None or not p else round(g / -p, 2)

    @property
    def expectativa_centavos(self) -> int | None:
        """Resultado médio por dia operado."""
        return None if not self.dias else round(self.total_centavos / len(self.dias))

    @property
    def drawdown(self) -> Drawdown | None:
        """Maior queda do resultado acumulado, de um pico (o início conta como pico zero)."""
        acum, pico, dia_pico = 0, 0, ""  # "" = antes do primeiro dia operado
        pior: Drawdown | None = None
        for d in self.dias:
            acum += d.liquido_centavos
            if acum > pico:
                pico, dia_pico = acum, d.data
            elif pico - acum > 0 and (pior is None or pico - acum > pior.centavos):
                pior = Drawdown(pico - acum, dia_pico, d.data)
        return pior


def _campo(l: Any, nome: str) -> Any:
    return l[nome] if nome in l.keys() else None


def custo_do_day_trade(l: Any) -> bool:
    """Custo das operações de day-trade (BM&F e IRRF). Multa por saldo devedor e custos de nota de
    bolsa ainda não liquidada não são do day-trade."""
    if l["categoria"] != "custos":
        return False
    return "multa" not in sem_acento(_campo(l, "descricao") or "") and _campo(l, "mercado") != "bovespa"


def resultado_diario(linhas: list[Any]) -> EstatisticaDayTrade:
    """Resultado líquido do day-trade por dia (ajuste + IRRF + custos BM&F) e estatísticas."""
    por_dia: dict[str, int] = {}
    for l in linhas:
        if l["categoria"] == "day_trade" or custo_do_day_trade(l):
            por_dia[l["data"]] = por_dia.get(l["data"], 0) + int(l["valor_centavos"])
    # só dias com ajuste de day-trade contam como dia operado (custo de nota de bolsa não)
    operados = {l["data"] for l in linhas if l["categoria"] == "day_trade"}
    dias = [DiaDayTrade(d, v) for d, v in sorted(por_dia.items()) if d in operados]
    return EstatisticaDayTrade(
        dias=dias, positivos=sum(1 for d in dias if d.liquido_centavos > 0),
        negativos=sum(1 for d in dias if d.liquido_centavos < 0),
        melhor=max(dias, key=lambda d: d.liquido_centavos, default=None),
        pior=min(dias, key=lambda d: d.liquido_centavos, default=None),
        total_centavos=sum(d.liquido_centavos for d in dias))


def dias_json(e: EstatisticaDayTrade) -> list[dict[str, Any]]:
    return [{"data": d.data, "valor_centavos": d.liquido_centavos, "valor": formatar_brl(d.liquido_centavos)}
            for d in e.dias]


ALIQUOTA_DAY_TRADE_PCT = 20
DARF_MINIMO_CENTAVOS = 1000  # abaixo de R$ 10 não se paga: soma no mês seguinte


@dataclass(frozen=True)
class DarfMes:
    mes: str  # AAAA-MM
    resultado_centavos: int  # ajustes + custos operacionais, sem IRRF
    prejuizo_compensado_centavos: int
    base_centavos: int
    imposto_centavos: int  # 20% da base
    irrf_usado_centavos: int
    darf_centavos: int  # a pagar até o vencimento (0 se ficou abaixo do mínimo)
    prejuizo_a_compensar_centavos: int  # ao fim do mês
    irrf_a_compensar_centavos: int  # ao fim do mês
    vencimento: str  # último dia útil do mês seguinte (sem contar feriados)


def _ultimo_dia_util_do_mes_seguinte(mes: str) -> str:
    a, m = int(mes[:4]), int(mes[5:7])
    a2, m2 = (a + 1, 1) if m == 12 else (a, m + 1)
    a3, m3 = (a2 + 1, 1) if m2 == 12 else (a2, m2 + 1)
    d = date(a3, m3, 1) - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.isoformat()


def darf_day_trade(linhas: list[Any]) -> list[DarfMes]:
    """Imposto do day-trade mês a mês (estimativa): 20% do lucro líquido depois de compensar o
    prejuízo de meses anteriores, menos o IRRF retido (o que sobra de IRRF vale nos meses seguintes
    do mesmo ano). DARF abaixo de R$ 10 acumula para o mês seguinte."""
    resultado: dict[str, int] = {}
    irrf: dict[str, int] = {}
    for l in linhas:
        mes = str(l["data"])[:7]
        if l["categoria"] == "day_trade" or custo_do_day_trade(l):
            v = int(l["valor_centavos"])
            if l["categoria"] == "custos" and "irrf" in sem_acento(_campo(l, "descricao") or ""):
                irrf[mes] = irrf.get(mes, 0) - v
            else:
                resultado[mes] = resultado.get(mes, 0) + v
    saida: list[DarfMes] = []
    prejuizo = irrf_saldo = pendente = 0
    ano = None
    for mes in sorted(set(resultado) | set(irrf)):
        if ano is not None and mes[:4] != ano:
            irrf_saldo = 0  # IRRF que sobra no ano vai para a declaração anual
        ano = mes[:4]
        res = resultado.get(mes, 0)
        compensado = min(prejuizo, max(res, 0))
        prejuizo += max(-res, 0) - compensado
        base = max(res, 0) - compensado
        imposto = (base * ALIQUOTA_DAY_TRADE_PCT + 50) // 100
        disponivel = irrf_saldo + irrf.get(mes, 0)
        usado = min(imposto, disponivel)
        irrf_saldo = disponivel - usado
        devido = imposto - usado + pendente
        darf, pendente = (devido, 0) if devido >= DARF_MINIMO_CENTAVOS else (0, devido)
        saida.append(DarfMes(mes, res, compensado, base, imposto, usado, darf, prejuizo, irrf_saldo,
                             _ultimo_dia_util_do_mes_seguinte(mes)))
    return saida


@dataclass(frozen=True)
class Rentabilidade:
    inicio: str
    fim: str
    dias: int
    capital_medio_centavos: int  # saldo inicial + aportes ponderados pelo tempo investido
    resultado_centavos: int
    pct: float | None


def rentabilidade(con: sqlite3.Connection, patrimonio_centavos: int, hoje: date) -> Rentabilidade | None:
    """Rentabilidade pelo método Modified Dietz: o resultado dividido pelo capital médio, em que
    cada aporte (ou resgate) pesa pela fração do período em que ficou investido."""
    reais = repo.todos(con)
    if not reais:
        return None
    inicio = date.fromisoformat(str(reais[0]["data"]))
    total_dias = (hoje - inicio).days
    if total_dias <= 0:
        return None
    inicial = int(reais[0]["saldo_centavos"]) - int(reais[0]["valor_centavos"])
    fluxos = [(date.fromisoformat(str(l["data"])), int(l["valor_centavos"]))
              for l in reais if l["categoria"] in ("aporte", "resgate")]
    liquido = sum(v for _, v in fluxos)
    capital = inicial + sum(v * (hoje - d).days / total_dias for d, v in fluxos)
    resultado = patrimonio_centavos - inicial - liquido
    pct = round(100 * resultado / capital, 1) if capital > 0 else None
    return Rentabilidade(inicio.isoformat(), hoje.isoformat(), total_dias, round(capital), resultado, pct)
