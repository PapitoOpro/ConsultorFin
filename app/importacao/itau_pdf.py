"""Parser do extrato de conta corrente do Itaú em PDF (texto, sem OCR)."""

import io
import re
from datetime import date, timedelta
from typing import Any

import pdfplumber

from app.dominio.dinheiro import data_br_para_iso, formatar_brl, iso_para_br, para_centavos
from app.importacao.base import ErroLeitura, LinhaImportada, ResultadoLeitura, eco

_ASSINATURA_PDF = b"%PDF"
_MARCADOR = re.compile(r"extrato\s+conta\s*/\s*lan[çc]amentos", re.IGNORECASE)
# Layout novo ("Extrato conta corrente"): saldo do dia em linha própria e sem o sinal.
_MARCADOR_NOVO = re.compile(r"extrato\s+conta\s+corrente\s+per[íi]odo\s+de\s+visualiza", re.IGNORECASE)
_VALOR = r"-?\d{1,3}(?:\.\d{3})*,\d{2}"
_SALDO_DIA_NOVO = re.compile(rf"^(\d{{2}}/\d{{2}}/\d{{4}})\s+({_VALOR})$")
_TOTAL_NOVO = re.compile(rf"\(=\)\s*saldo total dispon[íi]vel\s+R\$\s*({_VALOR})", re.IGNORECASE)
_INICIO_NOVO, _FIM_NOVO = "Lançamentos", "Posição consolidada"
_DATA = re.compile(r"^\d{2}/\d{2}/\d{4}$")
_SO_VALOR = re.compile(rf"^{_VALOR}$")
_X_DATA, _X_DESCRICAO = 90.0, 250.0  # limites das colunas, em pontos
_ALTURA_QUEBRA, _MESMA_LINHA = 22.0, 4.0
_LINHA = re.compile(r"^(\d{2}/\d{2}/\d{4})\s+(.+?)\s+(-?\d{1,3}(?:\.\d{3})*,\d{2})$")
_PERIODO = re.compile(r"(\d{2}/\d{2}/\d{4})\s+at[ée]\s+(\d{2}/\d{2}/\d{4})", re.IGNORECASE)
_CONTA = re.compile(r"conta:\s*([0-9][0-9\-]*)", re.IGNORECASE)
_MSG_INVALIDO = "O PDF não é um extrato de conta do Itaú legível (precisa ter texto, não ser imagem)."


def _linhas_visuais(palavras: list[dict[str, Any]]) -> list[tuple[float, list[dict[str, Any]]]]:
    linhas: list[tuple[float, list[dict[str, Any]]]] = []
    for p in sorted(palavras, key=lambda p: (p["top"], p["x0"])):
        if linhas and p["top"] - linhas[-1][0] <= _MESMA_LINHA:
            linhas[-1][1].append(p)
        else:
            linhas.append((p["top"], [p]))
    return [(topo, sorted(ps, key=lambda p: p["x0"])) for topo, ps in linhas]


def juntar_linhas(palavras: list[dict[str, Any]]) -> list[str]:
    """Uma linha de texto por registro de uma página: a descrição quebrada em várias linhas é
    reunida coluna a coluna (tipo do lançamento, depois descrição, depois valor)."""
    saida: list[str] = []
    data = valor = ""
    tipo: list[str] = []
    descricao: list[str] = []
    ultimo_topo = 0.0

    def fechar() -> None:
        nonlocal data
        if data:
            saida.append(" ".join(t for t in (data, *tipo, *descricao, valor) if t))
        data = ""

    for topo, ps in _linhas_visuais(palavras):
        textos = [p["text"] for p in ps]
        if ps[0]["x0"] < _X_DATA and _DATA.match(textos[0]):
            fechar()
            data, resto = textos[0], ps[1:]
            valor = resto.pop()["text"] if resto and _SO_VALOR.match(resto[-1]["text"]) else ""
            tipo, descricao = [], []
        elif data and ps[0]["x0"] >= _X_DATA and topo - ultimo_topo <= _ALTURA_QUEBRA:
            resto = ps
        else:
            fechar()
            saida.append(" ".join(textos))
            continue
        for p in resto:
            (tipo if p["x0"] < _X_DESCRICAO else descricao).append(p["text"])
        ultimo_topo = topo
    fechar()
    return saida


def extrair_texto(conteudo: bytes) -> str:
    """Texto de todas as páginas; levanta ValueError (mensagem em português) se ilegível."""
    try:
        with pdfplumber.open(io.BytesIO(conteudo)) as pdf:
            texto = "\n".join(p.extract_text() or "" for p in pdf.pages)
            if not _MARCADOR_NOVO.search(texto):
                return texto
            return "\n".join(l for p in pdf.pages for l in juntar_linhas(p.extract_words()))
    except Exception as exc:  # noqa: BLE001 - mensagem original pode ter conteúdo
        raise ValueError(_MSG_INVALIDO) from exc


def tem_extrato_itau_pdf(conteudo: bytes) -> bool:
    if not conteudo.startswith(_ASSINATURA_PDF):
        return False
    try:
        return _reconhecido(extrair_texto(conteudo))
    except ValueError:
        return False


def _reconhecido(texto: str) -> bool:
    return bool(_MARCADOR.search(texto) or _MARCADOR_NOVO.search(texto))


def _ler_novo(texto: str, res: ResultadoLeitura) -> None:
    """Só a seção de lançamentos realizados (ordem decrescente). O saldo do dia vem sem o "-":
    o sinal é recuperado voltando a partir do saldo total disponível, que é impresso com sinal.
    O último saldo, abaixo de todos os lançamentos, é o saldo anterior."""
    total = _TOTAL_NOVO.search(texto)
    if total is None:
        res.erros.append(ErroLeitura(0, "Saldo total disponível não encontrado no extrato."))
        return
    corrente = para_centavos(total.group(1))  # saldo antes de desfazer as linhas já lidas
    pendente: tuple[str, int] | None = None  # saldo do dia ainda sem lançamento abaixo dele
    dentro = False
    for num, bruta in enumerate(texto.splitlines(), 1):
        linha = bruta.strip()
        if linha == _INICIO_NOVO:
            dentro = True
        elif linha.startswith(_FIM_NOVO):
            break
        if not dentro:
            continue
        try:
            if (m := _SALDO_DIA_NOVO.match(linha)):
                data, impresso = data_br_para_iso(m.group(1)), abs(para_centavos(m.group(2)))
                if abs(corrente) != impresso:
                    res.erros.append(ErroLeitura(num, (
                        f"Saldo de {iso_para_br(data)} ({formatar_brl(impresso)}) não fecha "
                        "com os lançamentos; ignorado na conferência.")))
                    pendente = None
                    continue
                pendente = (data, corrente)
            elif (m := _LINHA.match(linha)):
                data, valor = data_br_para_iso(m.group(1)), para_centavos(m.group(3))
                res.linhas.append(LinhaImportada(data=data, descricao=m.group(2), valor_centavos=valor))
                corrente -= valor
                if pendente is not None:
                    res.saldos_dia[pendente[0]] = pendente[1]
                    pendente = None
        except ValueError:
            res.erros.append(ErroLeitura(num, f"Linha {num}: valor ou data inválidos '{eco(bruta)}'"))
    if pendente is not None and res.linhas:
        vespera = date.fromisoformat(min(l.data for l in res.linhas)) - timedelta(days=1)
        res.saldo_anterior = (vespera.isoformat(), pendente[1])


class ParserItauPdf:
    @staticmethod
    def final_numero(conteudo: bytes) -> str | None:
        try:
            m = _CONTA.search(extrair_texto(conteudo)[:2000])
        except ValueError:
            return None
        return m.group(1) if m else None

    def ler(self, conteudo: bytes) -> ResultadoLeitura:
        res = ResultadoLeitura(formato="pdf")
        try:
            texto = extrair_texto(conteudo)
        except ValueError as exc:
            res.erros.append(ErroLeitura(0, str(exc)))
            return res
        return self.ler_texto(texto)

    @staticmethod
    def ler_texto(texto: str) -> ResultadoLeitura:
        res = ResultadoLeitura(formato="pdf")
        if not _reconhecido(texto):
            res.erros.append(ErroLeitura(0, "Extrato do Itaú não reconhecido no PDF."))
            return res
        if (m := _CONTA.search(texto[:2000])):
            res.conta_numero = "".join(ch for ch in m.group(1) if ch.isdigit()) or None
        if (m := _PERIODO.search(texto)):
            try:
                res.periodo = (data_br_para_iso(m.group(1)), data_br_para_iso(m.group(2)))
            except ValueError:
                pass
        if _MARCADOR_NOVO.search(texto):
            _ler_novo(texto, res)
            return res
        for num, bruta in enumerate(texto.splitlines(), 1):
            m = _LINHA.match(bruta.strip())
            if m is None:
                continue
            data_txt, desc, valor_txt = m.groups()
            try:
                data = data_br_para_iso(data_txt)
                valor = para_centavos(valor_txt)
            except ValueError:
                res.erros.append(ErroLeitura(num, f"Linha {num}: valor ou data inválidos '{eco(bruta)}'"))
                continue
            if desc.upper().startswith("SALDO"):
                if desc.upper().startswith("SALDO ANTERIOR"):
                    res.saldo_anterior = (data, valor)
                else:
                    res.saldos_dia[data] = valor
                continue
            res.linhas.append(LinhaImportada(data=data, descricao=desc, valor_centavos=valor))
        return res
