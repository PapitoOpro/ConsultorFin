"""Consultas do consultor: finas camadas sobre o domínio, devolvendo dicts serializáveis.

Somente `resumo`, `vencimentos` e `projecao` escrevem: materializam as contas fixas e receitas
recorrentes (`gerar_recorrentes`, idempotente, como a tela Início) e informam quantas criaram em
`recorrentes_geradas`. As demais são puramente leitura.
"""
import re
from dataclasses import replace
from datetime import date, timedelta
from typing import Any

from app import config
from app.dominio import categorias as dom_categorias
from app.dominio import faturas as dom_faturas
from app.dominio import holerites as dom_hol
from app.dominio import investimentos as dom_inv
from app.dominio import lancamentos as dom_lanc
from app.dominio import painel, projecao as dom_proj
from app.dominio.dinheiro import formatar_brl, iso_para_br, somar_meses
from app.dominio.normalizacao import normalizar_descricao
from app.dominio.recorrentes import gerar_recorrentes
from app.dominio.saldo import saldo_atual
from app.repo import categorias as repo_categorias
from app.repo import contas as repo_contas
from app.repo import faturas as repo_faturas
from app.repo import holerites as repo_hol

MAX_LIMITE = 200
NOTA_TOTAIS = ("categorias por data da compra (itens de fatura); "
               "saídas por data do pagamento (caixa)")
LIMITE_PADRAO = 50
DIAS_PADRAO = 30


def dinheiro(campo: str, centavos: int) -> dict[str, Any]:
    return {f"{campo}_centavos": centavos, campo: formatar_brl(centavos)}


def data(campo: str, iso: str | None) -> dict[str, Any]:
    return {campo: iso, f"{campo}_br": None if iso is None else iso_para_br(iso)}


def _valor_conta(con: Any, hoje: date, c: Any) -> dict[str, Any]:
    """Conta corrente: saldo. Cartão: só a fatura em aberto (o 'saldo' de um cartão, soma das
    faturas já pagas, não significa dívida)."""
    if c["tipo"] == "cartao":
        return dinheiro("fatura_em_aberto", repo_faturas.total_em_aberto(con, int(c["id"])))
    return dinheiro("saldo", saldo_atual(con, int(c["id"]), hoje))


def _linha_saldo(con: Any, hoje: date, c: Any) -> dict[str, Any]:
    return {"id": int(c["id"]), "nome": c["nome"], "tipo": c["tipo"],
            **_valor_conta(con, hoje, c)}


def saldos(con: Any, hoje: date) -> dict[str, Any]:
    linhas = [_linha_saldo(con, hoje, c) for c in repo_contas.listar(con)]
    total = sum(l["saldo_centavos"] for l in linhas if l["tipo"] != "cartao")
    em_aberto = sum(l["fatura_em_aberto_centavos"] for l in linhas if l["tipo"] == "cartao")
    return {"contas": linhas, **dinheiro("saldo_total", total),
            **dinheiro("faturas_em_aberto_total", em_aberto),
            "observacao": "O saldo total só considera contas correntes; cartões mostram a fatura em aberto.",
            **data("hoje", hoje.isoformat())}


def _mes(hoje: date, mes: str | None) -> tuple[int, int]:
    return painel.interpretar_mes(mes, hoje)


def _meses_ate(hoje: date, fim: date, minimo: int = 1) -> int:
    """Quantos meses (a partir do mês de `hoje`) cobrem até `fim`."""
    return max(minimo, (fim.year * 12 + fim.month) - (hoje.year * 12 + hoje.month) + 1)


def _lanc_pendente(r: Any) -> dict[str, Any]:
    return {"id": int(r["id"]), "descricao": r["descricao"], "conta_id": int(r["conta_id"]),
            **data("data", r["data"]), **dinheiro("valor", int(r["valor_centavos"])),
            "estimado": bool(r["estimado"]), "recorrente": r["recorrente_id"] is not None,
            "parcela": (None if not r["grupo_parcela_uuid"]
                        else f"{r['parcela_atual']}/{r['parcela_total']}")}


def _totais_venc(v: dom_proj.Vencimentos) -> dict[str, Any]:
    """Totais como magnitudes positivas 'a pagar' (os itens mantêm valor negativo)."""
    return {**dinheiro("vencidas_total_a_pagar", -sum(int(r["valor_centavos"]) for r in v.vencidas)),
            **dinheiro("a_vencer_total_a_pagar", -sum(int(r["valor_centavos"]) for r in v.a_vencer))}


def resumo(con: Any, hoje: date, mes: str | None = None) -> dict[str, Any]:
    """Mesmos números da tela Início. Gera as recorrentes da janela de vencimentos (escreve,
    idempotente)."""
    ano, m = _mes(hoje, mes)
    geradas = gerar_recorrentes(
        con, hoje, _meses_ate(hoje, hoje + timedelta(days=config.JANELA_VENCER_DIAS)))
    entradas = dom_categorias.entradas_do_mes(con, ano, m)
    saidas = dom_categorias.despesas_do_mes(con, ano, m)
    lista = saldos(con, hoje)
    venc = dom_proj.vencimentos(con, hoje, config.JANELA_VENCER_DIAS)
    cats = painel.gastos_por_categoria(con, ano, m)
    return {
        **data("hoje", hoje.isoformat()), "mes": f"{ano:04d}-{m:02d}",
        "recorrentes_geradas": geradas, **dinheiro("entradas", entradas),
        **dinheiro("saidas", saidas), **dinheiro("sobra", entradas - saidas),
        **dinheiro("saldo_total", lista["saldo_total_centavos"]), "contas": lista["contas"],
        "vencidas": len(venc.vencidas), "a_vencer": len(venc.a_vencer), **_totais_venc(venc),
        "janela_dias": config.JANELA_VENCER_DIAS, "nota_totais": NOTA_TOTAIS,
        "maiores_categorias": [
            {"nome": n, **dinheiro("total", v)}
            for n, v in painel.top_com_outros([(c.nome, c.total_centavos) for c in cats],
                                              painel.TOP_ROSCA)],
        "comparativo": [
            {"mes": c["mes"], **dinheiro("entradas", c["entradas_centavos"]),
             **dinheiro("saidas", c["saidas_centavos"])}
            for c in painel.comparativo_mensal(con, ano, m)],
    }


def vencimentos(con: Any, hoje: date, dias: int = config.JANELA_VENCER_DIAS) -> dict[str, Any]:
    """Saídas pendentes vencidas e a vencer em `dias`. Gera as recorrentes dos meses cobertos
    (escreve, idempotente). Itens têm valor negativo; os totais `*_total_a_pagar` são
    magnitudes positivas."""
    fim = hoje + timedelta(days=dias)
    geradas = gerar_recorrentes(con, hoje, _meses_ate(hoje, fim, 2))
    v = dom_proj.vencimentos(con, hoje, dias)
    return {"dias": dias, **data("hoje", hoje.isoformat()), **data("ate", fim.isoformat()),
            "recorrentes_geradas": geradas,
            "vencidas": [_lanc_pendente(r) for r in v.vencidas],
            "a_vencer": [_lanc_pendente(r) for r in v.a_vencer], **_totais_venc(v)}


def projecao(con: Any, hoje: date, meses: int = config.MESES_PADRAO) -> dict[str, Any]:
    """Projeção de saldo. Gera as recorrentes dos `meses` meses (escreve, idempotente)."""
    if meses not in dom_proj.HORIZONTES:
        raise ValueError(f"Horizonte inválido: {meses} (use 3, 6 ou 12 meses).")
    geradas = gerar_recorrentes(con, hoje, meses)
    pontos = dom_proj.projetar(con, hoje, meses)
    return {"meses": meses, **data("hoje", hoje.isoformat()), "recorrentes_geradas": geradas,
            "primeiro_mes": pontos[0].mes, "ultimo_mes": pontos[-1].mes, "pontos": [
                {"mes": p.mes, **dinheiro("parcelas", p.parcelas_centavos),
                 **dinheiro("saida_pendente", p.saida_pendente_centavos),
                 **dinheiro("entrada_pendente", p.entrada_pendente_centavos),
                 **dinheiro("saldo_final", p.saldo_final_centavos),
                 "negativo": p.saldo_final_centavos < 0} for p in pontos]}


def gastos(con: Any, hoje: date, mes: str | None = None) -> dict[str, Any]:
    ano, m = _mes(hoje, mes)
    return {
        **data("hoje", hoje.isoformat()), "mes": f"{ano:04d}-{m:02d}",
        **dinheiro("saidas", dom_categorias.despesas_do_mes(con, ano, m)),
        **dinheiro("consumo", dom_categorias.consumo_do_mes(con, ano, m)),
        "nota_totais": NOTA_TOTAIS,
        "categorias": [
            {"id": c.id, "nome": c.nome, **dinheiro("total", c.total_centavos),
             "subcategorias": [{"id": s.id, "nome": s.nome, **dinheiro("total", s.total_centavos),
                                "n_lancamentos": s.n} for s in c.subs]}
            for c in painel.gastos_por_categoria(con, ano, m, por_pagamento=False)]}


def lancamentos(con: Any, hoje: date, *, de: str | None = None, ate: str | None = None,
                conta_id: int | None = None, categoria_id: int | None = None,
                sem_categoria: bool = False, tipo: str | None = None, status: str = "todos",
                texto: str = "", limite: int = LIMITE_PADRAO) -> dict[str, Any]:
    """Extrato filtrado, MAIS RECENTES PRIMEIRO. Sem `de`: últimos 30 dias; sem `ate`: hoje
    (o que vence adiante é assunto de vencimentos/projecao; use `ate` para ver o futuro)."""
    if not 1 <= limite <= MAX_LIMITE:
        raise dom_lanc.ErroLancamento(f"O limite deve estar entre 1 e {MAX_LIMITE}.")
    if tipo is not None and tipo not in dom_lanc.TIPOS:
        raise dom_lanc.ErroLancamento("Tipo inválido.")
    if status not in dom_lanc.STATUS:
        raise dom_lanc.ErroLancamento("Status inválido.")
    de = de or (hoje - timedelta(days=DIAS_PADRAO)).isoformat()
    ate = ate or hoje.isoformat()
    base = dom_lanc.Filtros(de=de, ate=ate, conta_id=conta_id, categoria_id=categoria_id,
                            sem_categoria=sem_categoria, tipo=tipo, texto=texto.strip()[:100],
                            status=status, recentes_primeiro=True)
    linhas: list[Any] = []
    primeira = dom_lanc.listar(con, base)
    pagina = primeira
    while True:
        linhas.extend(pagina.linhas)
        if len(linhas) >= limite or pagina.pagina >= pagina.paginas:
            break
        pagina = dom_lanc.listar(con, replace(base, pagina=pagina.pagina + 1))
    return {
        **data("hoje", hoje.isoformat()), "periodo": {**data("de", de), **data("ate", ate)},
        "limite": limite, "total": primeira.total, "truncado": primeira.total > limite,
        **dinheiro("entradas", primeira.entradas_centavos),
        **dinheiro("saidas", primeira.saidas_centavos),
        **dinheiro("liquido", primeira.liquido_centavos),
        **dinheiro("pendentes", primeira.pendentes_centavos),
        "lancamentos": [
            {"id": l.id, **data("data", l.data), "descricao": l.descricao, "conta": l.conta_nome,
             "categoria_id": l.categoria_id, "categoria": l.categoria_nome,
             **dinheiro("valor", l.valor_centavos), "tipo": l.tipo, "origem": l.origem,
             "compensado": l.compensado, "estimado": l.estimado, "observacao": l.observacao}
            for l in linhas[:limite]]}


def contas(con: Any, hoje: date) -> dict[str, Any]:
    return {"contas": [
        {"id": int(c["id"]), "nome": c["nome"], "tipo": c["tipo"], "instituicao": c["instituicao"],
         "final_numero": c["final_numero"],
         **dinheiro("saldo_inicial", int(c["saldo_inicial_centavos"])),
         **data("data_saldo_inicial", c["data_saldo_inicial"]),
         **_valor_conta(con, hoje, c)}
        for c in repo_contas.listar(con)]}


def categorias(con: Any, hoje: date) -> dict[str, Any]:
    return {"categorias": [
        {"id": int(c["id"]), "nome": c["nome"], "tipo": c["tipo"], "subcategorias": [
            {"id": int(s["id"]), "nome": s["nome"]}
            for s in dom_categorias.listar_subcategorias(con, int(c["id"]))]}
        for c in dom_categorias.listar_categorias(con)]}


def _cab_fatura(con: Any, f: Any, n_itens: int) -> dict[str, Any]:
    conta = repo_contas.obter(con, int(f["conta_id"]))
    div = int(f["total_impresso_centavos"]) - (
        int(f["total_calculado_centavos"]) + int(f["ajustes_resumo_centavos"]))
    return {
        "id": int(f["id"]), "conta_id": int(f["conta_id"]),
        "conta": conta["nome"] if conta else None, "competencia": f["competencia"],
        **data("vencimento", f["data_vencimento"]),
        **dinheiro("total", int(f["total_impresso_centavos"])),
        "status": "paga" if f["pagamento_lancamento_id"] is not None else "a_pagar",
        "n_itens": n_itens, "divergencia_centavos": div or None,
        # total impresso acima/abaixo da soma dos itens (+ ajustes)
        "divergencia_sentido": "acima" if div > 0 else ("abaixo" if div < 0 else "zero"),
        "divergencia": formatar_brl(abs(div)) if div else None,
        "residuo": _residuo(con, f)}


def _residuo(con: Any, f: Any) -> dict[str, Any] | None:
    """Saldo da fatura anterior carregado nesta (não é compra nem entra nos gastos)."""
    r = dom_faturas.residuo_da_fatura(con, f)
    if r is None:
        return None
    return {**dinheiro("valor", r.centavos), "situacao": r.situacao,
            "origem_competencia": r.origem_competencia,
            **({} if r.esperado_centavos is None else dinheiro("esperado", r.esperado_centavos))}


def faturas(con: Any, hoje: date, conta_id: int | None = None) -> dict[str, Any]:
    """Faturas importadas (mais recentes primeiro), só leitura."""
    return {"faturas": [
        _cab_fatura(con, f, len(repo_faturas.itens(con, int(f["id"]))))
        for f in repo_faturas.listar(con, conta_id)]}


def fatura_ver(con: Any, hoje: date, fatura_id: int) -> dict[str, Any]:
    """Cabeçalho e itens de uma fatura, só leitura."""
    fat, itens = dom_faturas.detalhe(con, fatura_id)
    nomes = {int(c["id"]): c["nome"] for c in repo_categorias.todas(con)}
    return {"fatura": _cab_fatura(con, fat, len(itens)), "itens": [
        {"id": int(i["id"]), **data("data", i["data"]), "descricao": i["descricao"],
         **dinheiro("valor", int(i["valor_centavos"])), "tipo": i["tipo"],
         "credito": int(i["valor_centavos"]) > 0,
         "categoria_id": i["categoria_id"], "categoria": nomes.get(i["categoria_id"]),
         "parcela": (f"{i['parcela_atual']}/{i['parcela_total']}"
                     if i["parcela_atual"] and i["parcela_total"] else None),
         "portador": i["final_cartao"]} for i in itens]}


def _linha_holerite(h: dom_hol.LinhaHolerite) -> dict[str, Any]:
    """Sem empresa nem nome de arquivo: só competência, tipo, valores e crédito."""
    return {"id": h.id, "competencia": h.competencia, "tipo": h.tipo,
            **dinheiro("bruto", h.bruto_centavos), **dinheiro("descontos", h.descontos_centavos),
            **dinheiro("liquido", h.liquido_centavos),
            "credito": {"status": h.credito, **data("data", h.credito_data)}}


def holerites(con: Any, hoje: date, ano: int | None = None,
              item: str | None = None) -> dict[str, Any]:
    """Holerites de um ano (padrão: o mais recente com holerite), totais e, com `item`, a soma
    dos descontos cujo texto contém o termo. Só leitura."""
    if ano is None:
        anos = dom_hol.anos_com_holerite(con)
        ano = anos[0] if anos else hoje.year
    linhas = dom_hol.listar_por_ano(con, ano)
    # A folha mensal já traz o salário todo no bruto e desconta o adiantamento: o bruto do
    # adiantamento só conta enquanto a folha do mesmo mês não foi importada. Do mesmo jeito, a
    # 2ª parcela do 13º traz o 13º inteiro e desconta a 1ª: só o 13º mais recente do titular
    # no ano conta. Férias contam sempre.
    com_folha = {h.competencia for h in linhas if h.tipo == "mensal"}
    ultimo_13: dict[int, str] = {}
    for h in linhas:
        if h.tipo == "decimo_terceiro":
            ultimo_13[h.titular_id] = max(ultimo_13.get(h.titular_id, ""), h.competencia)

    def conta_no_bruto(h: Any) -> bool:
        if h.tipo == "adiantamento":
            return h.competencia not in com_folha
        if h.tipo == "decimo_terceiro":
            return h.competencia == ultimo_13[h.titular_id]
        return True

    bruto = sum(h.bruto_centavos for h in linhas if conta_no_bruto(h))
    liquido = sum(h.liquido_centavos for h in linhas)
    saida: dict[str, Any] = {
        "ano": ano, "holerites": [_linha_holerite(h) for h in linhas],
        "totais_ano": {**dinheiro("bruto", bruto), **dinheiro("descontos", bruto - liquido),
                       **dinheiro("liquido", liquido)}}
    termo = normalizar_descricao(item or "")
    if termo:
        saida["total_item"] = {"termo": termo, **dinheiro(
            "total", repo_hol.total_por_descricao(con, ano, termo))}
    return saida


def holerite_detalhe(con: Any, holerite_id: int) -> dict[str, Any]:
    """Cabeçalho e itens de um holerite, só leitura."""
    hol, itens = dom_hol.detalhe(con, holerite_id)
    nomes = {int(c["id"]): c["nome"] for c in repo_categorias.todas(con)}
    linha = next(h for h in dom_hol.listar_por_ano(con, int(str(hol["competencia"])[:4]))
                 if h.id == holerite_id)
    return {"holerite": _linha_holerite(linha), "itens": [
        {"id": int(i["id"]), "descricao": i["descricao"], "natureza": i["natureza"],
         **dinheiro("valor", int(i["valor_centavos"])), "referencia": i["referencia"],
         "categoria_id": i["categoria_id"], "categoria": nomes.get(i["categoria_id"])}
        for i in itens]}


NOTA_INVESTIMENTOS = ("valores a custo (soma das notas de bolsa), não a preço de mercado; "
                      "módulo separado das finanças pessoais")


def investimentos(con: Any, hoje: date, mes: str | None = None) -> dict[str, Any]:
    """Corretora Clear: resumo do mês pedido (padrão: o mais recente) e evolução mensal. Só leitura."""
    if mes is not None and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", mes):
        raise dom_lanc.ErroLancamento("Mês inválido. Use AAAA-MM.")
    r = dom_inv.resumo(con)
    cart = dom_inv.carteira_atual(con)
    carteira = {} if cart is None else {"carteira": dom_inv.carteira_json(cart)}
    pat = dom_inv.patrimonio(con, cart)
    if pat is not None:
        carteira["patrimonio"] = dom_inv.patrimonio_json(pat)
    if r.vazio and cart is not None:
        return {"nota": NOTA_INVESTIMENTOS, "sem_extrato": True, **carteira}
    if r.vazio:
        return {"vazio": True, "mensagem": "Nenhum extrato da corretora importado ainda "
                "(Importar → Investimentos)."}
    escolhido = dom_inv.mes_padrao(r, mes)
    atual = next(m for m in r.meses if m.mes == escolhido)
    return {"nota": NOTA_INVESTIMENTOS, "mes": escolhido, "mes_pedido_existe": mes in (None, escolhido),
            **dinheiro("saldo_caixa", r.saldo_caixa), **data("ate", r.ultima_data),
            "mes_atual": dom_inv.mes_json(atual), **carteira,
            "dias_provisorios_notas": dom_inv.linhas_com_notas(con)[1],
            "meses": [dom_inv.mes_json(m) for m in r.meses]}


def notas(con: Any, hoje: date, mes: str | None = None) -> dict[str, Any]:
    """Notas de negociação da Clear já importadas no mês (padrão: o corrente). Só leitura."""
    from app.dominio.notas_negociacao import notas_json
    ano, m = painel.interpretar_mes(mes, hoje)
    inicio = date(ano, m, 1)
    fim = somar_meses(inicio, 1) - timedelta(days=1)
    lista = notas_json(con, inicio.isoformat(), fim.isoformat())
    return {"nota": NOTA_INVESTIMENTOS, "mes": f"{ano:04d}-{m:02d}", "total": len(lista),
            **dinheiro("liquido_total", sum(int(n["liquido_centavos"]) for n in lista)),
            "notas": lista}
