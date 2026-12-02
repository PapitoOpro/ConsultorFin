"""Normalização de descrições para a chave de deduplicação (independente do formato)."""
import hashlib
import re
import unicodedata

_NAO_ALFANUMERICO = re.compile(r"[\W_]+")


def normalizar_descricao(texto: str) -> str:
    """Sem acentos, minúsculas; todo trecho que não é letra/dígito vira um único espaço."""
    base = unicodedata.normalize("NFKD", texto.casefold())
    sem_marcas = "".join(c for c in base if not unicodedata.combining(c))
    return _NAO_ALFANUMERICO.sub(" ", sem_marcas).strip()


def so_letras(texto: str) -> str:
    """Só as letras (sem acentos, minúsculas): absorve acento quebrado e datas coladas,
    que mudam de um formato de extrato (CSV, OFX) para outro."""
    return re.sub(r"[^a-z]", "", normalizar_descricao(texto))


# Palavras que só dizem o meio ou a direção do movimento (variam entre layouts do mesmo banco).
_GENERICAS = frozenset(
    "pix qr qrs code transf transferencia recebido recebida enviado enviada pagamento pagto pag "
    "debito credito automatico aut entrada saida boleto ted doc de da do das dos em para com ltda"
    .split())


def palavras_chave(texto: str) -> set[str]:
    """Palavras de 3+ letras que identificam a contraparte (sem as genéricas)."""
    return {p for p in re.findall(r"[a-z]+", normalizar_descricao(texto))
            if len(p) >= 3 and p not in _GENERICAS}


def descricoes_compativeis(a: str, b: str) -> bool | None:
    """True se alguma palavra-chave de uma é prefixo de uma da outra (textos truncados);
    None se um dos lados não tem palavra-chave (nada a comparar)."""
    pa, pb = palavras_chave(a), palavras_chave(b)
    if not pa or not pb:
        return None
    return any(x.startswith(y) or y.startswith(x) for x in pa for y in pb)


def hash_chave_v2(conta_uuid: str, data: str, descricao_normalizada: str, valor_centavos: int,
                  ocorrencia: int) -> str:
    """Fórmula única da chave v2 (prefixo "v2|" separa o espaço de chaves do da legada)."""
    base = "|".join(("v2", conta_uuid, data, descricao_normalizada, str(valor_centavos),
                     str(ocorrencia)))
    return hashlib.sha256(base.encode("utf-8")).hexdigest()


def hash_chave_legada(conta_uuid: str, data: str, descricao: str, valor_centavos: int,
                      ocorrencia: int) -> str:
    """Chave anterior à v7 (descrição literal, sem prefixo). Nunca alterar."""
    base = "|".join((conta_uuid, data, descricao, str(valor_centavos), str(ocorrencia)))
    return hashlib.sha256(base.encode("utf-8")).hexdigest()
