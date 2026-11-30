"""Registro da última busca automática no Gmail e o aviso mostrado na tela Importar."""
import json
import logging
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from app import config
from app.repo import configuracoes

log = logging.getLogger(__name__)

CHAVE: str = "busca_gmail"
ATRASO: timedelta = timedelta(hours=36)
FUSO: timezone = timezone(timedelta(hours=-3))  # Brasília (sem horário de verão)


@dataclass(frozen=True)
class ResultadoBusca:
    """Resultado de uma das buscas: só contagens e mensagem segura em português."""

    ok: bool
    novas: int = 0
    sem_senha: int = 0
    ilegiveis: int = 0
    limite_atingido: bool = False
    erro: str | None = None


@dataclass(frozen=True)
class AvisoBusca:
    quando: str
    faturas_novas: int | None
    notas_novas: int | None
    problemas: tuple[str, ...]


def salvar(con: sqlite3.Connection, quando: datetime, faturas: ResultadoBusca,
           notas: ResultadoBusca) -> None:
    registro = {"quando": quando.isoformat(timespec="seconds"),
                "faturas": asdict(faturas), "notas": asdict(notas)}
    configuracoes.definir(con, CHAVE, json.dumps(registro, ensure_ascii=False))


def _resultado(dados: object) -> ResultadoBusca:
    """Confere os tipos do registro; levanta se algum não for o gravado por `salvar`."""
    r = ResultadoBusca(**dados)  # type: ignore[arg-type]
    contagens = (r.novas, r.sem_senha, r.ilegiveis)
    flags_ok = type(r.ok) is bool and type(r.limite_atingido) is bool
    contagens_ok = all(type(n) is int and n >= 0 for n in contagens)
    erro_ok = r.erro is None if r.ok else isinstance(r.erro, str)
    if not (flags_ok and contagens_ok and erro_ok):
        raise ValueError("Registro de busca inválido.")
    return r


def _problemas(faturas: ResultadoBusca, notas: ResultadoBusca, atrasada: bool) -> tuple[str, ...]:
    saida = [f"{rotulo}: {r.erro}" for rotulo, r in (("Faturas", faturas), ("Notas", notas)) if not r.ok]
    if notas.sem_senha > 0:
        saida.append(f"{notas.sem_senha} nota(s) não abriram: cadastre ou corrija a senha na tela "
                     "Investimentos.")
    if notas.ilegiveis > 0:
        saida.append(f"{notas.ilegiveis} nota(s) não foram lidas (layout não reconhecido).")
    if faturas.limite_atingido or notas.limite_atingido:
        saida.append(f"A busca atingiu o limite de {config.LIMITE_MENSAGENS_GMAIL} e-mails; as "
                     "mensagens mais antigas podem ter ficado de fora.")
    if atrasada:
        saida.append("A busca automática está atrasada: a última foi há mais de 36 horas.")
    return tuple(saida)


def aviso(con: sqlite3.Connection, agora: datetime) -> AvisoBusca | None:
    """None se a rotina nunca rodou ou se o registro não puder ser interpretado."""
    bruto = configuracoes.obter(con, CHAVE)
    if bruto is None:
        return None
    try:
        dados = json.loads(bruto)
        quando = datetime.fromisoformat(dados["quando"])
        faturas, notas = _resultado(dados["faturas"]), _resultado(dados["notas"])
        problemas = _problemas(faturas, notas, agora - quando > ATRASO)
        return AvisoBusca(quando.astimezone(FUSO).strftime("%d/%m/%Y às %H:%M"),
                          faturas.novas if faturas.ok else None, notas.novas if notas.ok else None,
                          problemas)
    except Exception as exc:  # noqa: BLE001 - só exibição: registro ruim não derruba a tela Importar
        log.warning("event=busca_diaria_registro_invalido erro=%s", type(exc).__name__)
        return None
