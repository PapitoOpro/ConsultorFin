"""Leitura da movimentação da B3 (movimentacao-AAAA-MM-DD-HH-MM-SS.xlsx). Só lê; nada é registrado."""
import io
import unicodedata
import warnings
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from openpyxl import load_workbook

from app.dominio.dinheiro import verificar_magnitude

_COLUNAS = {"entrada/saida": "sentido", "data": "data", "movimentacao": "tipo", "produto": "produto",
            "instituicao": "instituicao", "quantidade": "quantidade", "preco unitario": "preco",
            "valor da operacao": "valor"}
_MAX_LINHAS = 20000


class MovimentacaoIlegivel(ValueError):
    """Arquivo que não é uma movimentação B3 legível (mensagem em português)."""


@dataclass(frozen=True)
class MovimentoB3:
    data: str  # AAAA-MM-DD
    entrada: bool  # Credito = True, Debito = False
    tipo: str  # "Transferência - Liquidação", "Rendimento", "Compra"...
    codigo: str
    produto: str
    instituicao: str
    quantidade: float
    preco_centavos: int | None  # None quando a B3 traz "-"
    valor_centavos: int | None
    futuro: bool  # contrato futuro: a B3 não traz quantidade nem valor


@dataclass(frozen=True)
class MovimentacaoB3:
    movimentos: list[MovimentoB3]  # na ordem do arquivo (mais recente primeiro)


def _sem_acento(texto: str) -> str:
    base = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in base if not unicodedata.combining(c)).strip()


def _linhas(conteudo: bytes) -> list[list[tuple[Any, ...]]]:
    if conteudo[:2] != b"PK":
        raise MovimentacaoIlegivel("Envie a movimentação da B3 em .xlsx.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            wb = load_workbook(io.BytesIO(conteudo), data_only=True)
            return [[tuple(r) for r in ws.iter_rows(values_only=True, max_row=_MAX_LINHAS)]
                    for ws in wb.worksheets]
    except Exception as exc:  # noqa: BLE001 - qualquer falha vira mensagem amigável
        raise MovimentacaoIlegivel("Não foi possível ler a planilha.") from exc


def _cabecalho(linhas: list[tuple[Any, ...]]) -> tuple[int, dict[str, int]] | None:
    for i, linha in enumerate(linhas[:10]):
        achados = {_COLUNAS[r]: j for j, c in enumerate(linha)
                   if isinstance(c, str) and (r := _sem_acento(c)) in _COLUNAS}
        if len(achados) == len(_COLUNAS):
            return i, achados
    return None


def _centavos(valor: Any) -> int | None:
    if isinstance(valor, str) and valor.strip() in ("-", ""):
        return None
    if isinstance(valor, bool) or not isinstance(valor, (int, float, Decimal)):
        raise MovimentacaoIlegivel("Valor inválido na movimentação.")
    return verificar_magnitude(int((Decimal(str(valor)) * 100).to_integral_value(ROUND_HALF_UP)))


def _data(valor: Any) -> str:
    if isinstance(valor, datetime):
        return valor.date().isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    try:
        return datetime.strptime(str(valor).strip(), "%d/%m/%Y").date().isoformat()
    except ValueError as exc:
        raise MovimentacaoIlegivel("Data inválida na movimentação.") from exc


def _movimento(linha: tuple[Any, ...], col: dict[str, int]) -> MovimentoB3:
    sentido = _sem_acento(str(linha[col["sentido"]] or ""))
    if sentido not in ("credito", "debito"):
        raise MovimentacaoIlegivel("Entrada/Saída inválida na movimentação.")
    qtd = linha[col["quantidade"]]
    if isinstance(qtd, bool) or not isinstance(qtd, (int, float)) or qtd < 0:
        raise MovimentacaoIlegivel("Quantidade inválida na movimentação.")
    produto = " ".join(str(linha[col["produto"]] or "").split())[:200]
    partes = [p.strip() for p in produto.split(" - ")]
    futuro = len(partes) > 1 and _sem_acento(partes[0]) == "futuro"
    codigo = (partes[1] if futuro else partes[0]).upper()[:20]
    if not codigo:
        raise MovimentacaoIlegivel("Produto sem código na movimentação.")
    return MovimentoB3(
        data=_data(linha[col["data"]]), entrada=sentido == "credito",
        tipo=" ".join(str(linha[col["tipo"]] or "").split())[:80], codigo=codigo, produto=produto,
        instituicao=" ".join(str(linha[col["instituicao"]] or "").split())[:120],
        quantidade=float(qtd), preco_centavos=_centavos(linha[col["preco"]]),
        valor_centavos=_centavos(linha[col["valor"]]), futuro=futuro)


def parece_movimentacao_b3(conteudo: bytes) -> bool:
    try:
        return any(_cabecalho(linhas) for linhas in _linhas(conteudo))
    except MovimentacaoIlegivel:
        return False


def ler_movimentacao_b3(conteudo: bytes) -> MovimentacaoB3:
    movimentos: list[MovimentoB3] = []
    for linhas in _linhas(conteudo):
        cab = _cabecalho(linhas)
        if cab is None:
            continue
        inicio, col = cab
        for linha in linhas[inicio + 1:]:
            if not any(v not in (None, "") for v in linha):
                break
            movimentos.append(_movimento(linha, col))
    if not movimentos:
        raise MovimentacaoIlegivel("Não encontrei movimentos na planilha da B3.")
    return MovimentacaoB3(movimentos)
