"""Aplicação web ConsultorFin.

Execução (fábrica preguiçosa; importar este módulo não cria nem toca `data/`):
    uvicorn app.main:create_app --factory --port 8000
"""
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import config
from app.chat.estado import EstadoChat
from app.chat.processo import executar_claude
from app.chat.verificacao import chat_pode_iniciar
from app.db import conectar, migrar
from app.dominio.contas_pagar import contar_vencidas
from app.dominio.cripto import formatar_preco, formatar_usd
from app.dominio.dinheiro import fim_do_mes_iso, formatar_brl, iso_para_br
from app.relatorio.montar import limpar_expirados
from app.web.rotas import router_chat, routers
from app.web.seguranca import ProtecaoOrigemHost
from app.web.uploads import ArmazemFaturas, ArmazemHolerites, ArmazemUploads

WEB_DIR: Path = Path(__file__).resolve().parent / "web"


log = logging.getLogger(__name__)

# Tela de cada seção com envios (POST); seção fora daqui volta ao Início.
_TELA_DA_SECAO = {
    "importar": "/importar", "faturas": "/importar", "senhas": "/importar",
    "holerites": "/holerites", "investimentos": "/investimentos", "lancamentos": "/lancamentos",
    "cadastros": "/cadastros", "categorias": "/cadastros",
}


def _tela_para_reenviar(caminho: str) -> str:
    return _TELA_DA_SECAO.get(caminho.strip("/").split("/", 1)[0], "/")


async def _metodo_nao_permitido(request: Request, exc: StarletteHTTPException) -> Response:
    """O login do Cloudflare Access no meio de um envio devolve o navegador com GET a uma rota
    só POST: em vez do erro cru, volta à tela de origem pedindo para enviar de novo."""
    if (exc.status_code == 405 and request.method == "GET"
            and not request.headers.get("HX-Request")):
        log.info("event=envio_perdido caminho=%s", request.url.path)
        destino = _tela_para_reenviar(request.url.path)
        return RedirectResponse(f"{destino}?reenviar=1", status_code=303)
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code,
                        headers=getattr(exc, "headers", None))


def create_app(caminho_db: Path | None = None) -> FastAPI:
    destino = config.DB_PATH if caminho_db is None else caminho_db

    @asynccontextmanager
    async def lifespan(app_: FastAPI) -> AsyncIterator[None]:
        con = conectar(destino)
        try:
            migrar(con)
        finally:
            con.close()
        limpar_expirados(app_.state.dir_relatorios, datetime.now())
        yield

    app = FastAPI(title="ConsultorFin", lifespan=lifespan)
    app.add_exception_handler(405, _metodo_nao_permitido)  # type: ignore[arg-type]
    app.state.caminho_db = destino
    app.state.dir_relatorios = config.DIR_RELATORIOS  # testes sobrescrevem
    def contexto_menu(request: Request) -> dict[str, int]:
        """Vencidas para o selo do menu; qualquer falha vira 0 (o menu nunca derruba a página)."""
        if request.headers.get("HX-Request"):  # fragmentos HTMX não renderizam o menu
            return {"n_vencidas": 0}
        try:
            con = conectar(request.app.state.caminho_db)
            try:
                return {"n_vencidas": contar_vencidas(con, request.app.state.hoje_fn())}
            finally:
                con.close()
        except Exception as exc:  # noqa: BLE001
            log.error("event=n_vencidas_falhou erro=%s", type(exc).__name__)
            return {"n_vencidas": 0}

    templates = Jinja2Templates(directory=str(WEB_DIR / "templates"), context_processors=[contexto_menu])
    templates.env.filters["brl"] = formatar_brl
    templates.env.filters["usd"] = formatar_usd
    templates.env.filters["preco_usd"] = formatar_preco
    templates.env.filters["data_br"] = iso_para_br
    templates.env.filters["fim_do_mes"] = fim_do_mes_iso
    estaticos = (WEB_DIR / "static").rglob("*")
    templates.env.globals["versao_static"] = max((int(f.stat().st_mtime) for f in estaticos if f.is_file()), default=0)
    templates.env.globals["url_terminal"] = config.url_terminal()
    app.add_middleware(ProtecaoOrigemHost)
    app.state.templates = templates
    app.state.uploads = ArmazemUploads()
    app.state.faturas = ArmazemFaturas()
    app.state.holerites = ArmazemHolerites()
    app.state.hoje_fn = date.today  # relógio injetável (testes)
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")
    app.state.chat = EstadoChat()
    app.state.claude_fn = executar_claude  # testes trocam por um gerador falso
    for r in routers:
        app.include_router(r)
    chat_registrado: bool = config.chat_ativo() and chat_pode_iniciar()  # sem porteiro, sem chat
    if chat_registrado:
        app.include_router(router_chat)
    templates.env.globals["chat_ativo"] = chat_registrado  # só se as rotas existem de fato
    return app
