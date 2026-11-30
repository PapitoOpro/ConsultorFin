"""Busca diária no Gmail (faturas e notas da Clear): `python -m app.busca_diaria` (systemd timer)."""
import argparse
import logging
import sqlite3
import sys
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from app import config
from app.consultor import operacoes
from app.consultor.cli import mensagem_inesperada
from app.db import conectar, migrar
from app.dominio.busca_diaria import FUSO, ResultadoBusca, salvar
from app.dominio.dinheiro import somar_meses
from app.dominio.lancamentos import ErroLancamento

log = logging.getLogger(__name__)

Busca = Callable[[Any, date, str, str], dict[str, Any]]


def _buscar(con: sqlite3.Connection, etapa: str, busca: Busca, hoje: date, de: str, ate: str) -> ResultadoBusca:
    """Uma busca isolada: a falha vira resultado, com mensagem segura."""
    try:
        r = busca(con, hoje, de, ate)
    except ErroLancamento as exc:
        con.rollback()
        return ResultadoBusca(ok=False, erro=str(exc))
    except Exception as exc:  # noqa: BLE001 - nunca gravar nem imprimir texto da exceção
        con.rollback()
        log.warning("event=busca_diaria_falhou etapa=%s erro=%s", etapa, type(exc).__name__)
        return ResultadoBusca(ok=False, erro=mensagem_inesperada(exc))
    return ResultadoBusca(ok=True, novas=r["novas"], sem_senha=r.get("sem_senha", 0),
                          ilegiveis=r.get("ilegiveis", 0), limite_atingido=r["limite_atingido"])


def executar(con: sqlite3.Connection, agora: datetime) -> tuple[ResultadoBusca, ResultadoBusca]:
    """Busca o mês anterior e o atual, e grava o resultado."""
    hoje = agora.date()
    de = f"{somar_meses(hoje.replace(day=1), -1):%Y-%m}"
    ate = f"{hoje:%Y-%m}"
    faturas = _buscar(con, "faturas", operacoes.gmail_buscar, hoje, de, ate)
    notas = _buscar(con, "notas", operacoes.gmail_notas, hoje, de, ate)
    salvar(con, agora, faturas, notas)
    return faturas, notas


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.busca_diaria", description=__doc__)
    parser.add_argument("--db", default=None, help="Caminho do banco (padrão: data/consultorfin.db).")
    args = parser.parse_args(argv)
    caminho = Path(args.db) if args.db else config.DB_PATH
    if not caminho.is_file():
        sys.stderr.write("event=busca_diaria_falhou erro=SemBanco\n")
        return 1
    try:
        con = conectar(caminho)
        try:
            migrar(con)
            resultados = executar(con, datetime.now(FUSO))
        finally:
            con.close()
    except Exception as exc:  # noqa: BLE001 - nunca expor stack trace nem dados internos
        sys.stderr.write(f"event=busca_diaria_falhou erro={type(exc).__name__}\n")
        return 1
    for etapa, r in zip(("faturas", "notas"), resultados):
        sys.stdout.write(f"event=busca_diaria etapa={etapa} ok={r.ok} novas={r.novas} "
                         f"sem_senha={r.sem_senha} ilegiveis={r.ilegiveis}\n")
    return 0 if all(r.ok for r in resultados) else 1


if __name__ == "__main__":
    sys.exit(main())
