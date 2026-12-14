"""Orquestra a importação de extratos com deduplicação, numa única transação."""
import hashlib
import json
from collections.abc import Mapping
from typing import Any
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from app.db import transacao
from app.dominio.categorias import PADROES_FATURA_PADRAO, aplicar_regras, classificar_tipo
from app.dominio.lancamentos import chave_deduplicacao, chave_deduplicacao_legada
from app.dominio.normalizacao import descricoes_compativeis, normalizar_descricao, so_letras
from app.dominio.casamento import PropostaCasamento, propostas_com_detalhes  # noqa: F401 - reexport
from app.dominio.dinheiro import formatar_brl, iso_para_br
from app.importacao.base import ErroLeitura, LinhaImportada, Parser, ResultadoLeitura
from app.repo import categorias as repo_categorias, configuracoes, contas, faturas, importacoes, lancamentos


class ArquivoJaImportado(Exception):
    """Mesmo arquivo (hash) já importado e não desfeito para a conta."""


class LancamentosAnterioresAoSaldoInicial(ValueError):
    """O arquivo tem lançamentos anteriores à data do saldo inicial da conta (nada é importado)."""

    def __init__(self, quantidade: int, data_saldo_inicial: str, primeira_data: str,
                 saldo_anterior: tuple[str, int] | None) -> None:
        self.quantidade = quantidade
        self.data_saldo_inicial = data_saldo_inicial
        self.primeira_data = primeira_data
        self.saldo_anterior = saldo_anterior
        qtd = "1 lançamento" if quantidade == 1 else f"{quantidade} lançamentos"
        msg = (f"O arquivo tem {qtd} com data anterior à data do saldo inicial da conta "
               f"({iso_para_br(data_saldo_inicial)}); o primeiro é de {iso_para_br(primeira_data)}. "
               "Nada foi importado.")
        if saldo_anterior is not None:
            msg += (f" O extrato informa saldo anterior de {formatar_brl(saldo_anterior[1])} "
                    f"em {iso_para_br(saldo_anterior[0])}.")
        msg += (" Use \"Ajustar saldo inicial da conta\" para informar o saldo do início do "
                "extrato e importe de novo.")
        super().__init__(msg)


def _exigir_datas_validas(con: Any, conta_id: int, leitura: ResultadoLeitura) -> None:
    """Recusa o arquivo se algum lançamento for anterior à data do saldo inicial da conta."""
    _, data_inicial = contas.saldo_inicial_da_conta(con, conta_id)
    if data_inicial is None:
        return
    anteriores = [l.data for l in leitura.linhas if l.data < data_inicial]
    if anteriores:
        raise LancamentosAnterioresAoSaldoInicial(len(anteriores), data_inicial, min(anteriores),
                                                  leitura.saldo_anterior)


@dataclass
class ResumoImportacao:
    importacao_id: int
    total_lidos: int
    novos: int
    ignorados: int
    erros: list[ErroLeitura] = field(default_factory=list)
    faturas_casadas: list[int] = field(default_factory=list)


def _padroes_fatura(con: Any) -> list[str]:
    bruto = configuracoes.obter(con, "padroes_fatura")
    if bruto:
        try:
            lista = json.loads(bruto)
            if isinstance(lista, list) and all(isinstance(p, str) for p in lista):
                return lista
        except ValueError:
            pass
    return list(PADROES_FATURA_PADRAO)


@dataclass
class SimulacaoImportacao:
    total_lidos: int
    novos: int
    ignorados: int
    erros: list[ErroLeitura] = field(default_factory=list)


def _com_chaves(conta_uuid: str, linhas: list[LinhaImportada]
                ) -> list[tuple[LinhaImportada, str, str]]:
    """Cada linha com a chave nova (ocorrência sobre a descrição normalizada) e a legada
    (ocorrência sobre a descrição literal, como antes da v7)."""
    oc_nova: dict[tuple[str, str, int], int] = {}
    oc_legada: dict[tuple[str, str, int], int] = {}
    out: list[tuple[LinhaImportada, str, str]] = []
    for l in linhas:
        trio_n = (l.data, normalizar_descricao(l.descricao), l.valor_centavos)
        trio_l = (l.data, l.descricao, l.valor_centavos)
        oc_nova[trio_n] = oc_nova.get(trio_n, 0) + 1
        oc_legada[trio_l] = oc_legada.get(trio_l, 0) + 1
        out.append((
            l,
            chave_deduplicacao(conta_uuid, l.data, l.descricao, l.valor_centavos, oc_nova[trio_n]),
            chave_deduplicacao_legada(conta_uuid, l.data, l.descricao, l.valor_centavos,
                                      oc_legada[trio_l])))
    return out


JANELA_DIAS = 4  # data da transação x data de compensação (fim de semana + feriado)


class _Deduplicador:
    """Decide se cada linha do arquivo já está na conta. Cada lançamento existente cobre no
    máximo uma linha, para não esconder duas transações iguais do arquivo.

    Além da chave exata, reconhece a mesma transação vinda de outro formato ou layout: mesmo
    valor, data até JANELA_DIAS de distância e descrição compatível (mesmas letras no mesmo dia,
    ou uma palavra-chave em comum). Sem palavra-chave em algum dos lados (ex.: "PIX TRANSF 12 345"),
    só casa se um arquivo cobre a data do outro (o existente cai no período deste arquivo, ou a
    linha cai no período da importação do existente): aí a transação viria nos dois."""

    def __init__(self, con: Any, conta_id: int, leitura: ResultadoLeitura, imp_id: int | None) -> None:
        self.con, self.conta_id, self.imp_id = con, conta_id, imp_id
        datas = [l.data for l in leitura.linhas]
        self.periodo = leitura.periodo or ((min(datas), max(datas)) if datas else None)
        self.usados: set[int] = set()

    def ja_existe(self, l: LinhaImportada, nova: str, legada: str) -> bool:
        for chave in (nova, legada):
            lid = lancamentos.id_por_chave(self.con, chave)
            if lid is not None and lid not in self.usados:
                self.usados.add(lid)
                return True
        if lancamentos.chave_existe(self.con, nova) or lancamentos.chave_existe(self.con, legada):
            return True  # chave quitada (prevista baixada por esta transação)
        return self._parecida(l)

    def _parecida(self, l: LinhaImportada) -> bool:
        dia = date.fromisoformat(l.data)
        janela = timedelta(days=JANELA_DIAS)
        letras = so_letras(l.descricao)
        melhor: tuple[tuple[int, int], int] | None = None
        for r in lancamentos.importados_mesmo_valor(
                self.con, self.conta_id, l.valor_centavos, (dia - janela).isoformat(),
                (dia + janela).isoformat(), self.imp_id):
            if int(r["id"]) in self.usados:
                continue
            distancia = abs((date.fromisoformat(r["data"]) - dia).days)
            if distancia == 0 and letras and so_letras(r["descricao"]) == letras:
                nota = 0
            else:
                # origem 'holerite' etc.: a descrição foi reescrita pelo app, não serve de prova
                compativel = (descricoes_compativeis(l.descricao, r["descricao"])
                              if r["origem"] == "importado" else None)
                if compativel is False or (compativel is None and not self._cobertos(l, r)):
                    continue
                nota = 1 if compativel else 2
            if melhor is None or (nota, distancia) < melhor[0]:
                melhor = ((nota, distancia), int(r["id"]))
        if melhor is None:
            return False
        self.usados.add(melhor[1])
        return True

    def _cobertos(self, l: LinhaImportada, r: Any) -> bool:
        no_arquivo = self.periodo is not None and self.periodo[0] <= r["data"] <= self.periodo[1]
        ini, fim = r["periodo_inicio"], r["periodo_fim"]
        return no_arquivo or bool(ini and fim and ini <= l.data <= fim)


def simular_importacao(con: Any, conta_id: int, nome_arquivo: str, conteudo: bytes,
                       parser: Parser) -> SimulacaoImportacao:
    """Dry-run de `importar`: conta novos/ignorados/erros sem escrever nada."""
    arquivo_hash = hashlib.sha256(conteudo).hexdigest()
    conta_uuid = contas.uuid_da_conta(con, conta_id)
    criada = importacoes.criada_em_da_ativa_com_hash(con, conta_id, arquivo_hash)
    if criada is not None:
        raise ArquivoJaImportado(
            f"Este arquivo já foi importado em {iso_para_br(criada[:10])}. "
            "Desfaça a importação anterior para importá-lo de novo."
        )
    leitura = parser.ler(conteudo)
    _exigir_datas_validas(con, conta_id, leitura)
    novos = ignorados = 0
    dedup = _Deduplicador(con, conta_id, leitura, None)
    for l, nova, legada in _com_chaves(conta_uuid, leitura.linhas):
        if dedup.ja_existe(l, nova, legada):
            ignorados += 1
        else:
            novos += 1
    return SimulacaoImportacao(len(leitura.linhas), novos, ignorados, leitura.erros)


def conta_detectada(con: Any, conteudo: bytes, parser: Parser) -> int | None:
    """Conta cujo final_numero corresponde ao informado no arquivo (se o parser souber ler)."""
    extrator = getattr(parser, "final_numero", None)
    if extrator is None:
        return None
    final = extrator(conteudo)
    digitos = "".join(ch for ch in (final or "") if ch.isdigit())
    if not digitos:
        return None
    for conta_id, cadastrado in contas.ids_por_final_numero(con):
        d = "".join(ch for ch in cadastrado if ch.isdigit())
        if d and (digitos == d or digitos.endswith(d)):
            return conta_id
    return None


def importar(con: Any, conta_id: int, nome_arquivo: str, conteudo: bytes,
             parser: Parser, hoje: date,
             categorias: Mapping[int, int] | None = None) -> ResumoImportacao:
    """`categorias`: índice da linha do arquivo -> categoria escolhida na prévia (só vale para
    lançamentos novos; vence as regras automáticas)."""
    arquivo_hash = hashlib.sha256(conteudo).hexdigest()
    conta_uuid = contas.uuid_da_conta(con, conta_id)
    if importacoes.existe_ativa_com_hash(con, conta_id, arquivo_hash):
        raise ArquivoJaImportado(
            f"O arquivo '{nome_arquivo}' já foi importado para esta conta. "
            "Desfaça a importação anterior para importá-lo de novo."
        )
    leitura = parser.ler(conteudo)
    _exigir_datas_validas(con, conta_id, leitura)
    titular = configuracoes.obter(con, "nome_titular")
    padroes = _padroes_fatura(con)
    novos = ignorados = 0
    with transacao(con):
        imp_id = importacoes.criar(con, conta_id, nome_arquivo, arquivo_hash,
                                   datetime.combine(hoje, time()))
        dedup = _Deduplicador(con, conta_id, leitura, imp_id)
        for idx, (l, chave, legada) in enumerate(_com_chaves(conta_uuid, leitura.linhas)):
            if dedup.ja_existe(l, chave, legada):
                ignorados += 1
                continue
            lid = lancamentos.inserir_importado(con, conta_id, imp_id, l.data, l.descricao,
                                          l.valor_centavos, classificar_tipo(l.descricao, l.valor_centavos,
                                                             titular, padroes),
                                          chave)
            if categorias and idx in categorias:
                repo_categorias.definir_categoria_do_lancamento(con, lid, categorias[idx])
            novos += 1
        aplicar_regras(con, imp_id)
        datas = [l.data for l in leitura.linhas]
        importacoes.finalizar(con, imp_id, min(datas, default=None), max(datas, default=None),
                              len(leitura.linhas), novos, ignorados)
    from app.dominio.faturas_pagamento import casar_automaticamente
    casadas = casar_automaticamente(con)
    return ResumoImportacao(imp_id, len(leitura.linhas), novos, ignorados, leitura.erros, casadas)


class ImportacaoNaoEncontrada(ValueError):
    """Importação inexistente."""


def desfazer_importacao(con: Any, importacao_id: int, hoje: date | None = None) -> None:
    """Desfaz só a importação ativa mais recente da conta (uma anterior pode ter linhas
    das quais uma posterior, sobreposta, depende). `hoje` decide se um holerite liberado
    volta a ter entrada prevista (padrão: data do sistema)."""
    with transacao(con):
        imp = importacoes.obter(con, importacao_id)
        if imp is None:
            raise ImportacaoNaoEncontrada(f"Importação {importacao_id} não encontrada.")
        if imp["desfeita"]:
            raise ValueError(f"A importação #{importacao_id} já foi desfeita.")
        ultima = importacoes.ultima_ativa_da_conta(con, imp["conta_id"])
        if ultima is not None and int(ultima["id"]) != importacao_id:
            raise ValueError(
                f"Desfaça primeiro a importação mais recente (#{ultima['id']}, "
                f"{iso_para_br(str(ultima['criado_em'])[:10])}) desta conta; só a última "
                "importação ativa pode ser desfeita.")
        # Desfaz os casamentos (pendente volta a pendente; pago à mão volta a pago à mão,
        # com valor/estimado/data originais) e libera as chaves, para que reimportar volte
        # a criar as linhas.
        # Faturas pagas por linhas desta importação voltam a 'a pagar' (antes de remover as
        # linhas, que a fatura referencia).
        lancamentos.reabrir_faturas_pagas_pela_importacao(con, importacao_id)
        faturas.descasar_pagamentos_da_importacao(con, importacao_id)
        lancamentos.reabrir_pendentes_quitados_da_importacao(con, importacao_id)
        lancamentos.apagar_chaves_quitadas_da_importacao(con, importacao_id)
        # Holerites ligados a linhas desta importação voltam a uma entrada prevista (FK).
        from app.dominio.holerites import liberar_vinculos_da_importacao
        liberar_vinculos_da_importacao(con, importacao_id, hoje)
        lancamentos.remover_importados_da_importacao(con, importacao_id)
        importacoes.marcar_desfeita(con, importacao_id)
