"""Tela Importar: envio, prévia, confirmação, conciliação, casamento e histórico."""
import logging
from datetime import date, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.dominio import busca_diaria, cofre_senhas
from app.dominio.casamento import confirmar_casamento
from app.dominio.faturas_pagamento import (
    FaturaNaoEncontrada, Pendencias, confirmar_pagamento, desfazer_pagamento, detalhar_casadas,
    pendencias, situacao_pagamento,
)
from app.dominio.dinheiro import ValorMuitoAlto, para_centavos
from app.dominio.lancamentos import interpretar_id, opcoes_categorias
from app.dominio.saldo import ajustar_saldo_inicial, comparar_saldo_informado, conciliar, saldo_inicial_e_estimativa, texto_saldo_informado
from app.importacao.base import FormatoNaoSuportado, Parser, ResultadoLeitura
from app.importacao.deteccao import detectar, exigir_ofx_valido
from app.importacao.itau_pdf import tem_extrato_itau_pdf
from app.importacao.excel import ArquivoIlegivel, ParserExcel, listar_colunas
from app.importacao.servico import (
    ArquivoJaImportado, ImportacaoNaoEncontrada, LancamentosAnterioresAoSaldoInicial, conta_detectada,
    desfazer_importacao, importar, propostas_com_detalhes, simular_importacao,
)
from app.repo import contas, faturas as repo_faturas, importacoes, titulares
from app.web.deps import get_con
from app.web.uploads import Envio

log = logging.getLogger(__name__)
router = APIRouter()

LIMITE_BYTES = 5 * 1024 * 1024
EXTENSOES = {".csv", ".xlsx", ".ofx", ".ofc", ".pdf"}
TIPOS_CONTA = {"corrente": "Conta corrente", "poupanca": "Poupança", "cartao": "Cartão"}
LINHAS_PREVIA = 10
MSG_ILEGIVEL = "Não foi possível ler o arquivo. Verifique se é um arquivo OFX, CSV ou uma planilha Excel válida."


class ErroImportacao(Exception):
    """Erro de validação mostrado ao usuário (mensagem em português)."""

    def __init__(self, mensagem: str, status: int = 400) -> None:
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.status = status


def _render(request: Request, nome: str, ctx: dict[str, Any], status: int = 200) -> HTMLResponse:
    ctx = {"ativo": "importar", **ctx}
    return request.app.state.templates.TemplateResponse(request, f"importar/{nome}", ctx, status_code=status)


def _pagina_inicial(request: Request, con: Any, erro: str | None = None, aviso: str | None = None,
                    status: int = 200, fatura: dict[str, Any] | None = None,
                    holerite: dict[str, Any] | None = None,
                    fatura_importada: dict[str, str] | None = None) -> HTMLResponse:
    """`fatura`: estado do formulário de fatura em PDF (erro, envio guardado, pedir senha);
    `holerite`: estado do formulário de holerite (erro)."""
    return _render(request, "index.html", {
        "contas": contas.listar(con), "historico": importacoes.listar_com_conta(con),
        "desfaziveis": importacoes.ids_ultimas_ativas(con),
        "tipos": TIPOS_CONTA, "erro": erro, "aviso": aviso, "fatura": fatura or {},
        "holerite": holerite or {}, "busca": busca_diaria.aviso(con, datetime.now(busca_diaria.FUSO)), "senhas_guardadas": cofre_senhas.listar(con), "faturas_importadas": repo_faturas.listar_importadas(con), "titulares": titulares.listar(con),
        "titular_padrao": titulares.ultimo_usado(con),
        "pendencias": _pendencias(request, con), "fatura_importada": fatura_importada}, status)


def _pendencias(request: Request, con: Any) -> Pendencias | None:
    """Bloco Faturas e pagamentos; falha aqui não derruba a tela (bloco omitido)."""
    try:
        return pendencias(con, request.app.state.hoje_fn())
    except Exception as exc:  # noqa: BLE001
        log.error("event=pendencias_faturas_falhou erro=%s", type(exc).__name__)
        return None


def _ler_upload(arquivo: UploadFile) -> tuple[str, bytes]:
    nome = Path((arquivo.filename or "").replace("\\", "/")).name[:200]
    if Path(nome).suffix.lower() not in EXTENSOES:
        raise ErroImportacao("Formato não aceito. Envie um arquivo .csv, .xlsx, .ofx ou .pdf.")
    conteudo = arquivo.file.read(LIMITE_BYTES + 1)
    if len(conteudo) > LIMITE_BYTES:
        raise ErroImportacao("O arquivo excede o limite de 5 MB.", 413)
    if not conteudo.strip():
        raise ErroImportacao("O arquivo está vazio.")
    try:
        exigir_ofx_valido(nome, conteudo)
    except FormatoNaoSuportado as exc:
        raise ErroImportacao(str(exc)) from exc
    return nome, conteudo


def _mapa(data: str, descricao: str, valor: str) -> dict[str, str] | None:
    if data and descricao and valor:
        return {"data": data, "descricao": descricao, "valor": valor}
    return None


def _parser(nome: str, conteudo: bytes, mapa: dict[str, str] | None) -> Parser | None:
    """Parser pelo mapeamento manual ou pela detecção automática (revalidado a cada passo)."""
    if mapa is not None:
        return ParserExcel(mapa)
    try:
        return detectar(conteudo, nome)
    except FormatoNaoSuportado as exc:
        raise ErroImportacao(str(exc)) from exc


def _ler(parser: Parser, conteudo: bytes) -> ResultadoLeitura:
    try:
        return parser.ler(conteudo)
    except Exception as exc:  # noqa: BLE001 - nunca expor stack trace ao usuário
        log.warning("event=leitura_falhou erro=%s", type(exc).__name__)
        raise ErroImportacao(MSG_ILEGIVEL) from exc


def _envio(request: Request, token: str) -> Envio:
    envio = request.app.state.uploads.obter(token) if token else None
    if envio is None:
        raise ErroImportacao("Envio expirado ou não encontrado. Envie o arquivo novamente.")
    return envio


def _conta_id(con: Any, texto: str) -> int | None:
    texto = texto.strip()
    if not (texto.isascii() and texto.isdigit() and len(texto) <= 18):
        return None
    conta = contas.obter(con, int(texto))
    return None if conta is None else int(conta["id"])


def _previa(request: Request, con: Any, token: str, envio: Envio, conta_txt: str,
            mapa: dict[str, str] | None, aviso: str | None = None) -> HTMLResponse:
    parser = _parser(envio.nome, envio.conteudo, mapa)
    lista_contas = contas.listar(con)
    base: dict[str, Any] = {"token": token, "nome": envio.nome, "mapa": mapa,
                            "tipos": TIPOS_CONTA, "contas": lista_contas}
    if parser is None:
        try:
            colunas, amostra = listar_colunas(envio.conteudo)
        except ArquivoIlegivel as exc:
            raise ErroImportacao(str(exc)) from exc
        return _render(request, "mapeamento.html", {**base, "colunas": colunas, "amostra": amostra,
                                                    "conta_id": conta_txt})
    leitura = _ler(parser, envio.conteudo)
    conta_id = _conta_id(con, conta_txt)
    detectada = conta_detectada(con, envio.conteudo, parser)
    if conta_id is None and detectada is not None:
        conta_id = detectada
    elif conta_id is None and len(lista_contas) == 1:
        conta_id = int(lista_contas[0]["id"])
    ctx = {**base, "conta_id": conta_id, "detectada": detectada is not None and detectada == conta_id,
           "leitura": leitura, "amostra": leitura.linhas[:LINHAS_PREVIA], "resumo": None,
           "categorias_saida": opcoes_categorias(con, "saida"),
           "categorias_entrada": opcoes_categorias(con, "entrada"),
           "ja_importado": None, "bloqueio": None,
           "sugestao": leitura.saldo_anterior, "sugestao_estimada": False, "estimativa_sem_prefill": None}
    estimado = leitura.saldo_anterior_estimado
    if leitura.saldo_anterior is None and estimado is not None:
        if leitura.saldo_informado is None:  # DTASOF <= DTEND: estimativa exata
            ctx["sugestao"], ctx["sugestao_estimada"] = estimado, True
        elif leitura.periodo is not None:  # há movimentos entre DTEND e DTASOF: não preenche
            ctx["estimativa_sem_prefill"] = {
                "valor": estimado[1], "data": estimado[0], "fim": leitura.periodo[1],
                "saldo_data": leitura.saldo_informado[0]}
    if conta_id is not None:
        try:
            ctx["resumo"] = simular_importacao(con, conta_id, envio.nome, envio.conteudo, parser)
        except ArquivoJaImportado as exc:
            ctx["ja_importado"] = str(exc)
        except LancamentosAnterioresAoSaldoInicial as exc:
            ctx["bloqueio"] = str(exc)
    return _render(request, "previa.html", {**ctx, "aviso": aviso})


MSG_REENVIAR = ("Sua sessão expirou durante o envio e ele não chegou ao app. Nada foi gravado: "
                "envie o arquivo de novo.")


TEXTOS_SITUACAO = {
    "casado": "Fatura importada. O pagamento do banco já está casado com ela.",
    "escolher": "Fatura importada. Escolha o pagamento do banco em Faturas e pagamentos, abaixo.",
    "aguardando": ("Fatura importada. O pagamento ainda não está no extrato: importe o extrato "
                   "depois de pagar."),
}


def _aviso_fatura_importada(con: Any, texto: str) -> dict[str, str] | None:
    """Situação do pagamento da fatura recém-importada; id inválido ou inexistente: None."""
    from app.web.rotas.faturas import destino_lancamentos  # import local: evita ciclo
    try:
        fid = interpretar_id(texto, "Fatura")
        situacao = situacao_pagamento(con, fid)
        fat = repo_faturas.obter(con, fid)
    except (ValueError, FaturaNaoEncontrada):
        return None
    except Exception as exc:  # noqa: BLE001 - a fatura já foi gravada: a tela não pode cair
        log.error("event=aviso_fatura_falhou erro=%s", type(exc).__name__)
        return None
    if fat is None:
        return None
    return {"texto": TEXTOS_SITUACAO[situacao],
            "link": destino_lancamentos(int(fat["conta_id"]), str(fat["data_vencimento"]))}


@router.get("/importar", response_class=HTMLResponse)
def pagina(request: Request, con: Any = Depends(get_con), reenviar: str = "",
           fatura_importada: str = "") -> HTMLResponse:
    aviso = _aviso_fatura_importada(con, fatura_importada) if fatura_importada else None
    return _pagina_inicial(request, con, erro=MSG_REENVIAR if reenviar else None,
                           fatura_importada=aviso)


def _pdf_eh_extrato(arquivo: UploadFile) -> bool:
    """PDF de extrato de conta do Itaú segue o fluxo de extrato; os demais, o de fatura."""
    conteudo = arquivo.file.read(LIMITE_BYTES + 1)
    arquivo.file.seek(0)
    return len(conteudo) <= LIMITE_BYTES and tem_extrato_itau_pdf(conteudo)


@router.post("/importar/previa", response_class=HTMLResponse)
def previa(request: Request, con: Any = Depends(get_con),
           arquivo: UploadFile | None = File(None), token: str = Form(""),
           conta_id: str = Form(""), mapa_data: str = Form(""), mapa_descricao: str = Form(""),
           mapa_valor: str = Form("")) -> Response:
    if arquivo is not None and Path(arquivo.filename or "").suffix.lower() == ".pdf"             and not _pdf_eh_extrato(arquivo):
        from app.web.rotas.faturas import previa_de_upload  # import local: evita ciclo
        return previa_de_upload(request, con, arquivo, "", "")
    try:
        if arquivo is not None and arquivo.filename:
            nome, conteudo = _ler_upload(arquivo)
            token = request.app.state.uploads.guardar(nome, conteudo)
            envio = _envio(request, token)
        elif token:
            envio = _envio(request, token)
        else:
            raise ErroImportacao("Selecione um arquivo para importar.")
        return _previa(request, con, token, envio, conta_id, _mapa(mapa_data, mapa_descricao, mapa_valor))
    except ErroImportacao as e:
        return _pagina_inicial(request, con, erro=e.mensagem, status=e.status)


@router.post("/importar/conta", response_class=HTMLResponse)
def criar_conta_rota(request: Request, con: Any = Depends(get_con), nome: str = Form(""),
                     tipo: str = Form("corrente"), saldo_inicial: str = Form("0,00"),
                     data_saldo_inicial: str = Form(""), final_numero: str = Form(""),
                     token: str = Form("")) -> Response:
    try:
        nome = nome.strip()[:80]
        if not nome:
            raise ErroImportacao("Informe o nome da conta.")
        if tipo not in TIPOS_CONTA:
            raise ErroImportacao("Tipo de conta inválido.")
        try:
            saldo = para_centavos(saldo_inicial)
        except ValueError as exc:
            raise ErroImportacao("Saldo inicial inválido.") from exc
        try:
            data_iso = date.fromisoformat(data_saldo_inicial).isoformat()
        except ValueError as exc:
            raise ErroImportacao("Data do saldo inicial inválida.") from exc
        envio = _envio(request, token) if token else None
        novo_id = contas.criar_conta(con, nome, tipo, final_numero=final_numero.strip()[:20] or None,
                                     saldo_inicial_centavos=saldo, data_saldo_inicial=data_iso)
        if token and envio is not None:
            return _previa(request, con, token, envio, str(novo_id), None)
        return RedirectResponse("/importar", status_code=303)
    except ErroImportacao as e:
        return _pagina_inicial(request, con, erro=e.mensagem, status=e.status)


@router.post("/importar/conta/saldo", response_class=HTMLResponse)
def ajustar_saldo(request: Request, con: Any = Depends(get_con), conta_id: str = Form(""),
                  saldo_inicial: str = Form(""), data_saldo_inicial: str = Form(""),
                  token: str = Form(""), mapa_data: str = Form(""), mapa_descricao: str = Form(""),
                  mapa_valor: str = Form("")) -> HTMLResponse:
    """Ajusta saldo inicial/data da conta; com envio pendente, volta à prévia."""
    try:
        conta = _conta_id(con, conta_id)
        if conta is None:
            raise ErroImportacao("Conta não encontrada.")
        try:
            saldo = para_centavos(saldo_inicial)
        except ValorMuitoAlto as exc:
            raise ErroImportacao("Valor muito alto. O máximo é R$ 10.000.000.000,00.") from exc
        except ValueError as exc:
            raise ErroImportacao("Saldo inicial inválido.") from exc
        try:
            ajustar_saldo_inicial(con, conta, saldo, data_saldo_inicial.strip())
        except ValueError as exc:
            raise ErroImportacao(str(exc)) from exc
        aviso = "Saldo inicial da conta atualizado."
        envio = request.app.state.uploads.obter(token) if token else None
        if envio is not None:
            return _previa(request, con, token, envio, str(conta),
                           _mapa(mapa_data, mapa_descricao, mapa_valor), aviso=aviso)
        return _pagina_inicial(request, con, aviso=aviso)
    except ErroImportacao as e:
        return _pagina_inicial(request, con, erro=e.mensagem, status=e.status)


def _categorias_escolhidas(con: Any, valores: list[str], total: int) -> dict[int, int]:
    """Categoria por linha (lista alinhada às linhas do arquivo; '' = sem escolha)."""
    if not any(v.strip() for v in valores):
        return {}
    if len(valores) != total:
        raise ErroImportacao("As categorias não correspondem às linhas do arquivo. Envie o arquivo novamente.")
    validas = {cid for cid, _, _ in opcoes_categorias(con)}
    escolhidas: dict[int, int] = {}
    for i, v in enumerate(valores):
        v = v.strip()
        if not v:
            continue
        if not (v.isascii() and v.isdigit() and int(v) in validas):
            raise ErroImportacao("Categoria inválida. Envie o arquivo novamente.")
        escolhidas[i] = int(v)
    return escolhidas


@router.post("/importar/confirmar", response_class=HTMLResponse)
def confirmar(request: Request, con: Any = Depends(get_con), token: str = Form(""),
              conta_id: str = Form(""), mapa_data: str = Form(""), mapa_descricao: str = Form(""),
              mapa_valor: str = Form(""), categorias: list[str] = Form(default_factory=list)
              ) -> HTMLResponse:
    try:
        envio = _envio(request, token)
        conta = _conta_id(con, conta_id)
        if conta is None:
            raise ErroImportacao("Conta não encontrada.")
        parser = _parser(envio.nome, envio.conteudo, _mapa(mapa_data, mapa_descricao, mapa_valor))
        if parser is None:
            raise ErroImportacao("Formato do arquivo não reconhecido. Envie o arquivo novamente.")
        leitura = _ler(parser, envio.conteudo)
        if not leitura.linhas:
            raise ErroImportacao("Nenhuma linha válida encontrada no arquivo; nada foi importado.")
        escolhidas = _categorias_escolhidas(con, categorias, len(leitura.linhas))
        try:
            resumo = importar(con, conta, envio.nome, envio.conteudo, parser,
                              request.app.state.hoje_fn(), escolhidas)
        except (ArquivoJaImportado, LancamentosAnterioresAoSaldoInicial) as exc:
            raise ErroImportacao(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - transacao() já fez rollback
            log.error("event=importacao_falhou erro=%s", type(exc).__name__)
            raise ErroImportacao("Não foi possível concluir a importação. Nada foi gravado.", 500) from exc
        request.app.state.uploads.descartar(token)
        ctx: dict[str, Any] = {"nome": envio.nome, "resumo": resumo,
                               "tem_saldos": bool(leitura.saldos_dia) or leitura.saldo_informado is not None, "conciliacao": None,
                               "data_saldo_inicial": None, "propostas": [], "falha_conferencia": False,
                               "informado": None, "texto_informado": None, "estimativa_circular": False,
                               "casadas": [], "n_pendencias": 0}
        try:  # a importação já foi gravada: falha aqui não pode virar erro 500
            ctx["conciliacao"] = conciliar(con, conta, leitura.saldos_dia)
            ctx["data_saldo_inicial"] = contas.saldo_inicial_da_conta(con, conta)[1]
            ctx["estimativa_circular"] = saldo_inicial_e_estimativa(
                con, conta, leitura.saldo_anterior_estimado)
            if leitura.saldo_informado is not None and leitura.periodo is not None:
                ctx["informado"] = comparar_saldo_informado(con, conta, leitura.saldo_informado)
                if ctx["informado"] is not None:
                    ctx["texto_informado"] = texto_saldo_informado(ctx["informado"], leitura.periodo[1])
            ctx["propostas"] = propostas_com_detalhes(con, conta, resumo.importacao_id)
        except Exception as exc:  # noqa: BLE001
            log.error("event=conferencia_falhou erro=%s", type(exc).__name__)
            ctx["falha_conferencia"] = True
        try:  # independente da conferência: o casamento automático já foi gravado
            ctx["casadas"] = detalhar_casadas(con, resumo.faturas_casadas)
            pend = pendencias(con, request.app.state.hoje_fn())
            ctx["n_pendencias"] = len(pend.faturas) + len(pend.pagamentos)
        except Exception as exc:  # noqa: BLE001
            log.error("event=pendencias_faturas_falhou erro=%s", type(exc).__name__)
        return _render(request, "resultado.html", ctx)
    except ErroImportacao as e:
        return _pagina_inicial(request, con, erro=e.mensagem, status=e.status)


@router.post("/importar/casamento/confirmar", response_class=HTMLResponse)
def casamento(request: Request, con: Any = Depends(get_con), pendente_id: str = Form(""),
              lancamento_id: str = Form("")) -> HTMLResponse:
    # Erros voltam no próprio fragmento (status 200) para o HTMX trocar a proposta pela mensagem.
    try:
        confirmar_casamento(con, interpretar_id(pendente_id), interpretar_id(lancamento_id))
    except ValueError as exc:
        return _render(request, "_casamento_resultado.html", {"erro": str(exc)})
    except Exception as exc:  # noqa: BLE001 - transacao() já fez rollback
        log.error("event=casamento_falhou erro=%s", type(exc).__name__)
        return _render(request, "_casamento_resultado.html",  # 200: o HTMX só troca em 2xx
                       {"erro": "Não foi possível confirmar o casamento. Nada foi alterado."})
    return _render(request, "_casamento_resultado.html", {"erro": None})


def _resultado_pagamento(request: Request, con: Any, retorno: str, acao: str, mensagem: str,
                         falha: str, executar: Any) -> HTMLResponse:
    """Casar/desfazer pagamento de fatura pela tela Importar. Erros voltam no fragmento, com
    status 200 (o HTMX só troca em 2xx). retorno "bloco": devolve o bloco Faturas e pagamentos
    inteiro, recalculado (um pagamento casado some das outras faturas); "resultado": a linha e
    a contagem de pendências do resultado da importação; senão, só a linha."""
    erro: str | None = None
    try:
        executar()
        log.info("event=fatura_pagamento_%s origem=importar", acao)
    except ValueError as exc:
        erro = str(exc)
    except Exception as exc:  # noqa: BLE001 - a transação já fez rollback
        log.error("event=fatura_pagamento_%s_falhou erro=%s", acao, type(exc).__name__)
        erro = falha
    ctx: dict[str, Any] = {"erro": erro, "mensagem": None if erro else mensagem}
    if retorno == "bloco":
        return _render(request, "_faturas_pagamentos.html",
                       {"bloco_erro": erro, "bloco_mensagem": ctx["mensagem"],
                        "pendencias": _pendencias(request, con)})
    if retorno == "resultado":  # atualiza a contagem de pendências do resultado (HTMX oob)
        pend = _pendencias(request, con)
        ctx |= {"oob_pendencias": pend is not None,
                "n_pendencias": 0 if pend is None else len(pend.faturas) + len(pend.pagamentos)}
    return _render(request, "_casamento_resultado.html", ctx)


@router.post("/importar/fatura-pagamento/confirmar", response_class=HTMLResponse)
def fatura_pagamento_confirmar(request: Request, con: Any = Depends(get_con),
                               fatura_id: str = Form(""), lancamento_id: str = Form(""),
                               retorno: str = Form("")) -> HTMLResponse:
    return _resultado_pagamento(
        request, con, retorno, "casado", "Pagamento casado: fatura paga.",
        "Não foi possível casar o pagamento. Nada foi alterado.",
        lambda: confirmar_pagamento(con, interpretar_id(fatura_id, "Fatura"),
                                    interpretar_id(lancamento_id)))


@router.post("/importar/fatura-pagamento/desfazer", response_class=HTMLResponse)
def fatura_pagamento_desfazer(request: Request, con: Any = Depends(get_con),
                              fatura_id: str = Form(""), retorno: str = Form("")) -> HTMLResponse:
    return _resultado_pagamento(
        request, con, retorno, "desfeito", "Pagamento desfeito: a fatura voltou a pendente.",
        "Não foi possível desfazer o pagamento. Nada foi alterado.",
        lambda: desfazer_pagamento(con, interpretar_id(fatura_id, "Fatura")))


@router.post("/importar/{importacao_id}/desfazer")
def desfazer(importacao_id: int, request: Request, con: Any = Depends(get_con)) -> Response:
    try:
        desfazer_importacao(con, importacao_id, request.app.state.hoje_fn())
    except ImportacaoNaoEncontrada:
        return _pagina_inicial(request, con, erro="Importação não encontrada.", status=404)
    except ValueError as exc:
        return _pagina_inicial(request, con, erro=str(exc), status=400)
    except Exception as exc:  # noqa: BLE001 - transacao() já fez rollback
        log.error("event=desfazer_falhou erro=%s", type(exc).__name__)
        return _pagina_inicial(request, con, status=500,
                               erro="Não foi possível desfazer a importação. Nada foi alterado.")
    return _pagina_inicial(request, con, aviso="Importação desfeita.")
