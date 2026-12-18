"""Acesso ao SQLite e migrações versionadas por PRAGMA user_version."""
import sqlite3
import unicodedata
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from app import config

CATEGORIAS_INICIAIS: tuple[str, ...] = (
    "Moradia", "Mercado", "Transporte", "Saúde", "Lazer", "Assinaturas", "Educação", "Outros",
)

_SCHEMA_V1 = """
CREATE TABLE contas (
  id INTEGER PRIMARY KEY,
  uuid TEXT UNIQUE NOT NULL,
  nome TEXT NOT NULL,
  instituicao TEXT,
  tipo TEXT NOT NULL,
  final_numero TEXT,
  saldo_inicial_centavos INTEGER NOT NULL DEFAULT 0,
  data_saldo_inicial TEXT
);
CREATE TABLE categorias (
  id INTEGER PRIMARY KEY,
  uuid TEXT UNIQUE NOT NULL,
  nome TEXT NOT NULL,
  pai_id INTEGER REFERENCES categorias(id)
);
CREATE TABLE importacoes (
  id INTEGER PRIMARY KEY,
  arquivo_nome TEXT NOT NULL,
  arquivo_hash TEXT NOT NULL,
  conta_id INTEGER REFERENCES contas(id),
  periodo_inicio TEXT, periodo_fim TEXT,
  total_lidos INTEGER, total_novos INTEGER, total_ignorados INTEGER,
  criado_em TEXT NOT NULL,
  desfeita INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE recorrentes (
  id INTEGER PRIMARY KEY,
  uuid TEXT UNIQUE NOT NULL,
  nome TEXT NOT NULL,
  tipo TEXT NOT NULL CHECK (tipo IN ('entrada','saida')),
  dia INTEGER NOT NULL,
  valor_estimado_centavos INTEGER NOT NULL,
  categoria_id INTEGER REFERENCES categorias(id),
  conta_id INTEGER REFERENCES contas(id),
  ativa INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE lancamentos (
  id INTEGER PRIMARY KEY,
  uuid TEXT UNIQUE NOT NULL,
  conta_id INTEGER NOT NULL REFERENCES contas(id),
  data TEXT NOT NULL,
  descricao TEXT NOT NULL,
  valor_centavos INTEGER NOT NULL,
  tipo TEXT NOT NULL,
  categoria_id INTEGER REFERENCES categorias(id),
  chave_deduplicacao TEXT UNIQUE NOT NULL,
  origem TEXT NOT NULL,
  importacao_id INTEGER REFERENCES importacoes(id),
  observacao TEXT,
  data_compensacao TEXT,
  compensado INTEGER NOT NULL DEFAULT 1,
  estimado INTEGER NOT NULL DEFAULT 0,
  grupo_parcela_uuid TEXT,
  parcela_atual INTEGER,
  parcela_total INTEGER,
  recorrente_id INTEGER REFERENCES recorrentes(id)
);
CREATE TABLE regras_categoria (
  id INTEGER PRIMARY KEY,
  padrao TEXT NOT NULL,
  categoria_id INTEGER NOT NULL REFERENCES categorias(id),
  prioridade INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE chaves_quitadas (
  chave TEXT PRIMARY KEY,
  pendente_id INTEGER,
  importacao_id INTEGER
);
CREATE TABLE configuracoes (
  chave TEXT PRIMARY KEY,
  valor TEXT
);
"""


def _migracao_1(con: sqlite3.Connection) -> None:
    for sql in filter(str.strip, _SCHEMA_V1.split(";")):
        con.execute(sql)
    con.executemany(
        "INSERT INTO categorias (uuid, nome) VALUES (?, ?)",
        [(str(uuid.uuid4()), nome) for nome in CATEGORIAS_INICIAIS],
    )


def _migracao_2(con: sqlite3.Connection) -> None:
    con.execute(
        "CREATE TABLE recorrentes_pulados ("
        " recorrente_id INTEGER NOT NULL REFERENCES recorrentes(id),"
        " mes TEXT NOT NULL,"
        " PRIMARY KEY (recorrente_id, mes))"
    )


def _migracao_3(con: sqlite3.Connection) -> None:
    con.execute("ALTER TABLE lancamentos ADD COLUMN competencia TEXT")
    con.execute(
        "UPDATE lancamentos SET competencia = substr(data, 1, 7) WHERE recorrente_id IS NOT NULL"
    )


# Lista numerada: MIGRACOES[i] leva o banco da versão i para i+1. Só acrescentar ao fim.
def _migracao_4(con: sqlite3.Connection) -> None:
    con.execute("ALTER TABLE chaves_quitadas ADD COLUMN valor_original_centavos INTEGER")
    con.execute("ALTER TABLE chaves_quitadas ADD COLUMN estimado_original INTEGER")


def _migracao_5(con: sqlite3.Connection) -> None:
    # Estado do lançamento antes do casamento (pago à mão volta a pago à mão no desfazer).
    con.execute("ALTER TABLE chaves_quitadas ADD COLUMN compensado_original INTEGER")
    con.execute("ALTER TABLE chaves_quitadas ADD COLUMN data_compensacao_original TEXT")


def chave_nome(nome: str | None) -> str:
    """Chave de comparação de nomes: sem caixa, acento e espaços nas pontas/repetidos."""
    return " ".join(sem_acento(nome).split())


def _inserir_categoria(con: sqlite3.Connection, nome: str, pai_id: int | None, tipo: str) -> int:
    cur = con.execute(
        "INSERT INTO categorias (uuid, nome, pai_id, tipo, nome_chave) VALUES (?,?,?,?,?)",
        (str(uuid.uuid4()), nome, pai_id, tipo, chave_nome(nome)),
    )
    return int(cur.lastrowid or 0)


def _carregar_padrao(con: sqlite3.Connection) -> None:
    """Carrega a lista padrão; reaproveita (sem duplicar) o que já existe. Idempotente."""
    from app.dominio.taxonomia import PADRAO  # só dados

    raizes: dict[str, int] = {}
    for tipo, cat, sub in PADRAO:
        chave = chave_nome(cat)
        if chave not in raizes:
            row = con.execute(
                "SELECT id FROM categorias WHERE pai_id IS NULL AND nome_chave = ?", (chave,)
            ).fetchone()
            if row is None:
                raizes[chave] = _inserir_categoria(con, cat, None, tipo)
            else:
                raizes[chave] = int(row[0])
                con.execute("UPDATE categorias SET tipo = ? WHERE id = ?", (tipo, raizes[chave]))
        existe = con.execute(
            "SELECT 1 FROM categorias WHERE pai_id = ? AND nome_chave = ?",
            (raizes[chave], chave_nome(sub)),
        ).fetchone()
        if existe is None:
            _inserir_categoria(con, sub, raizes[chave], tipo)
    con.execute(
        "UPDATE categorias SET tipo = (SELECT p.tipo FROM categorias p WHERE p.id = categorias.pai_id)"
        " WHERE pai_id IS NOT NULL"
    )


def _migracao_6(con: sqlite3.Connection) -> None:
    """Categorias com tipo (entrada/saída), nomes únicos entre irmãos e lista padrão.

    Unicidade: coluna nome_chave (mantida pelo código, via chave_nome) + índice único comum em
    (COALESCE(pai_id, 0), nome_chave); evita depender de função Python registrada na conexão."""
    con.execute(
        "ALTER TABLE categorias ADD COLUMN tipo TEXT CHECK (tipo IN ('entrada','saida'))"
    )
    con.execute("ALTER TABLE categorias ADD COLUMN nome_chave TEXT")
    # Terceiro nível legado (sub sob sub) vira filha da raiz, mantendo o id e as referências.
    pais = {int(r["id"]): r["pai_id"] for r in con.execute("SELECT id, pai_id FROM categorias")}

    def raiz_de(i: int) -> int:
        while pais[i] is not None:
            i = int(pais[i])
        return i

    for i, pai in pais.items():
        if pai is not None and pais[int(pai)] is not None:
            con.execute("UPDATE categorias SET pai_id = ? WHERE id = ?", (raiz_de(i), i))
    linhas = con.execute(
        "SELECT id, nome, COALESCE(pai_id, 0) AS pai FROM categorias ORDER BY id"
    ).fetchall()
    # Nomes originais ficam reservados: renomear nunca colide com o nome literal de outra irmã.
    reservados = {(int(r["pai"]), chave_nome(str(r["nome"]))) for r in linhas}
    vistos: set[tuple[int, str]] = set()
    for r in linhas:
        pai = int(r["pai"])
        base = " ".join(str(r["nome"]).split())
        nome, chave = base, chave_nome(base)
        n = 2
        while (pai, chave) in vistos:  # duplicata legada entre irmãs: renomeia a posterior
            nome = f"{base} ({n})"
            chave = chave_nome(nome)
            while (pai, chave) in reservados:
                n += 1
                nome = f"{base} ({n})"
                chave = chave_nome(nome)
            n += 1
        vistos.add((pai, chave))
        con.execute("UPDATE categorias SET nome = ?, nome_chave = ? WHERE id = ?", (nome, chave, r["id"]))
    con.execute(
        "CREATE UNIQUE INDEX ux_categorias_irmas ON categorias (COALESCE(pai_id, 0), nome_chave)"
    )
    con.execute("UPDATE categorias SET tipo = 'saida' WHERE pai_id IS NULL")
    # Antigas categorias padrão sem uso (lançamentos, recorrentes, regras, filhas) são removidas;
    # as em uso (ou com o nome da lista nova, reaproveitadas na carga) permanecem.
    # Lê a lista viva de propósito: mudanças futuras na lista exigem uma nova migração.
    from app.dominio.taxonomia import PADRAO

    novas = {chave_nome(c) for _, c, _ in PADRAO}
    for nome in CATEGORIAS_INICIAIS:
        if chave_nome(nome) in novas:
            continue
        con.execute(
            "DELETE FROM categorias WHERE pai_id IS NULL AND nome_chave = ?"
            " AND NOT EXISTS (SELECT 1 FROM lancamentos WHERE categoria_id = categorias.id)"
            " AND NOT EXISTS (SELECT 1 FROM recorrentes WHERE categoria_id = categorias.id)"
            " AND NOT EXISTS (SELECT 1 FROM regras_categoria WHERE categoria_id = categorias.id)"
            " AND NOT EXISTS (SELECT 1 FROM categorias f WHERE f.pai_id = categorias.id)",
            (chave_nome(nome),),
        )
    _carregar_padrao(con)


def _normalizar_v7(texto: str) -> str:
    """Cópia congelada da normalização usada pela v7; mudanças futuras na função viva
    (`normalizar_descricao`) exigem uma nova migração."""
    import re

    base = unicodedata.normalize("NFKD", texto.casefold())
    sem_marcas = "".join(c for c in base if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", " ", sem_marcas).strip()


def _migracao_7(con: sqlite3.Connection) -> None:
    """Chave de deduplicação independente do formato (CSV x OFX).

    Recalcula `chave_deduplicacao` das linhas importadas com a fórmula v2 (helper único
    `hash_chave_v2`): ocorrência = posição dentro de (conta, data, descrição normalizada, valor).
    Lacunas de casamento: uma linha casada antes da v7 saiu de `lancamentos` e deixou sua chave
    legada em `chaves_quitadas`. Para cada descrição literal sobrevivente, a k-ésima ocorrência
    legada cuja chave está em `chaves_quitadas` é um espaço OCUPADO; as sobreviventes (por id)
    preenchem os demais k. No grupo normalizado, os espaços de todas as grafias são ordenados
    (sobrevivente: pelo id; ocupado: logo após a sobrevivente anterior da mesma grafia, ou logo
    antes da próxima) e numerados 1..n; assim as sobreviventes mantêm a ocorrência original.
    Não toca `manual:` nem `chaves_quitadas`. Tudo em memória, com checagem de unicidade antes
    de escrever; idempotente (só depende de `chaves_quitadas`, não das chaves atuais)."""
    from app.dominio.normalizacao import hash_chave_legada, hash_chave_v2

    linhas = con.execute(
        "SELECT l.id, l.data, l.descricao, l.valor_centavos, l.chave_deduplicacao, c.uuid AS cu"
        " FROM lancamentos l JOIN contas c ON c.id = l.conta_id"
        " WHERE l.origem = 'importado' ORDER BY l.id"
    ).fetchall()
    quitadas = {str(r[0]) for r in con.execute("SELECT chave FROM chaves_quitadas")}
    grupos: dict[tuple[str, str, str, int], dict[str, list[int]]] = {}
    for r in linhas:
        cu, data, valor = str(r["cu"]), str(r["data"]), int(r["valor_centavos"])
        grupo = (cu, data, _normalizar_v7(str(r["descricao"])), valor)
        grupos.setdefault(grupo, {}).setdefault(str(r["descricao"]), []).append(int(r["id"]))
    novas: dict[int, str] = {}
    for (cu, data, norm, valor), por_grafia in grupos.items():
        itens: list[tuple[tuple[int, int], int | None]] = []
        for literal, ids in por_grafia.items():
            restantes = list(ids)
            anterior: int | None = None
            k = 0
            while True:
                k += 1
                ocupado = hash_chave_legada(cu, data, literal, valor, k) in quitadas
                if not ocupado and not restantes:
                    break  # sobreviventes esgotadas e sem mais espaços ocupados em seguida
                if ocupado:
                    ordem = (anterior, 1) if anterior is not None else (restantes[0], -1)
                    itens.append((ordem, None))
                else:
                    anterior = restantes.pop(0)
                    itens.append(((anterior, 0), anterior))
        itens.sort(key=lambda it: it[0])
        for posicao, (_, lid) in enumerate(itens, 1):
            if lid is not None:
                novas[lid] = hash_chave_v2(cu, data, norm, valor, posicao)
    if len(set(novas.values())) != len(novas):
        raise RuntimeError("Migração v7: chaves novas repetidas; nada foi alterado.")
    ocupadas = {str(r[0]) for r in con.execute(
        "SELECT chave_deduplicacao FROM lancamentos WHERE origem <> 'importado'")}
    if ocupadas & set(novas.values()):
        raise RuntimeError("Migração v7: chave nova já usada por outra linha; nada foi alterado.")
    antigas = {int(r["id"]): str(r["chave_deduplicacao"]) for r in linhas}
    mudam = [(i, k) for i, k in novas.items() if k != antigas[i]]
    # Duas fases: uma chave nova pode ser a antiga de outra linha que também muda.
    con.executemany("UPDATE lancamentos SET chave_deduplicacao = ? WHERE id = ?",
                    [(f"v7-tmp:{i}", i) for i, _ in mudam])
    con.executemany("UPDATE lancamentos SET chave_deduplicacao = ? WHERE id = ?",
                    [(k, i) for i, k in mudam])


def _migracao_8(con: sqlite3.Connection) -> None:
    """Faturas de cartão (PDF) e seus itens."""
    con.execute(
        "CREATE TABLE faturas ("
        " id INTEGER PRIMARY KEY,"
        " uuid TEXT UNIQUE NOT NULL,"
        " conta_id INTEGER NOT NULL REFERENCES contas(id),"
        " competencia TEXT NOT NULL,"
        " data_vencimento TEXT NOT NULL,"
        " data_fechamento TEXT,"
        " emissor TEXT, bandeira TEXT, produto TEXT,"
        " total_impresso_centavos INTEGER NOT NULL,"
        " total_calculado_centavos INTEGER NOT NULL,"
        " ajustes_resumo_centavos INTEGER NOT NULL DEFAULT 0,"
        " arquivo_hash TEXT NOT NULL,"
        " arquivo_nome TEXT,"
        " lancamento_id INTEGER REFERENCES lancamentos(id),"
        " pagamento_lancamento_id INTEGER REFERENCES lancamentos(id),"
        " criado_em TEXT NOT NULL,"
        " UNIQUE (conta_id, competencia))"
    )
    con.execute(
        "CREATE TABLE fatura_itens ("
        " id INTEGER PRIMARY KEY,"
        " uuid TEXT UNIQUE NOT NULL,"
        " fatura_id INTEGER NOT NULL REFERENCES faturas(id) ON DELETE CASCADE,"
        " ordem INTEGER NOT NULL,"
        " data TEXT NOT NULL,"
        " descricao TEXT NOT NULL,"
        " valor_centavos INTEGER NOT NULL,"
        " tipo TEXT NOT NULL,"
        " categoria_id INTEGER REFERENCES categorias(id),"
        " categoria_banco TEXT,"
        " parcela_atual INTEGER, parcela_total INTEGER,"
        " grupo_parcela_uuid TEXT,"
        " final_cartao TEXT)"
    )
    con.execute("CREATE INDEX idx_fatura_itens_fatura ON fatura_itens(fatura_id)")


def _migracao_9(con: sqlite3.Connection) -> None:
    """Índices únicos parciais: uma linha de fatura e um pagamento do banco pertencem a no
    máximo uma fatura. Duplicata existente (possível na v8) aborta antes de criar."""
    for coluna in ("lancamento_id", "pagamento_lancamento_id"):
        repetido = con.execute(
            f"SELECT 1 FROM faturas WHERE {coluna} IS NOT NULL"  # noqa: S608 - coluna fixa
            f" GROUP BY {coluna} HAVING COUNT(*) > 1 LIMIT 1").fetchone()
        if repetido is not None:
            raise RuntimeError(f"Migração v9: {coluna} repetido em faturas; nada foi alterado.")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_faturas_lancamento ON faturas(lancamento_id)"
                " WHERE lancamento_id IS NOT NULL")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_faturas_pagamento"
                " ON faturas(pagamento_lancamento_id) WHERE pagamento_lancamento_id IS NOT NULL")


def _migracao_10(con: sqlite3.Connection) -> None:
    """Holerites (PDF) e seus itens; uma linha de entrada pertence a no máximo um holerite."""
    con.execute(
        "CREATE TABLE holerites ("
        " id INTEGER PRIMARY KEY,"
        " uuid TEXT UNIQUE NOT NULL,"
        " conta_id INTEGER NOT NULL REFERENCES contas(id),"
        " competencia TEXT NOT NULL,"
        " tipo TEXT NOT NULL CHECK (tipo IN ('adiantamento','mensal')),"
        " empresa TEXT,"
        " total_vencimentos_centavos INTEGER NOT NULL,"
        " total_descontos_centavos INTEGER NOT NULL,"
        " liquido_centavos INTEGER NOT NULL,"
        " arquivo_hash TEXT NOT NULL,"
        " arquivo_nome TEXT,"
        " lancamento_id INTEGER REFERENCES lancamentos(id),"
        " criado_em TEXT NOT NULL,"
        " UNIQUE (competencia, tipo))"
    )
    con.execute(
        "CREATE TABLE holerite_itens ("
        " id INTEGER PRIMARY KEY,"
        " uuid TEXT UNIQUE NOT NULL,"
        " holerite_id INTEGER NOT NULL REFERENCES holerites(id) ON DELETE CASCADE,"
        " ordem INTEGER NOT NULL,"
        " codigo TEXT,"
        " descricao TEXT NOT NULL,"
        " referencia TEXT,"
        " natureza TEXT NOT NULL CHECK (natureza IN ('provento','desconto')),"
        " valor_centavos INTEGER NOT NULL,"
        " categoria_id INTEGER REFERENCES categorias(id))"
    )
    con.execute("CREATE INDEX idx_holerite_itens_holerite ON holerite_itens(holerite_id)")
    con.execute("CREATE UNIQUE INDEX ux_holerites_lancamento ON holerites(lancamento_id)"
                " WHERE lancamento_id IS NOT NULL")


def _migracao_11(con: sqlite3.Connection) -> None:
    """Linha da fatura = o que o banco cobra: total impresso (pendente) ou o valor do
    pagamento casado (parcial inclusive). Antes valia a soma dos itens."""
    con.execute(
        "UPDATE lancamentos SET valor_centavos = ("
        " SELECT -f.total_impresso_centavos FROM faturas f WHERE f.lancamento_id = lancamentos.id)"
        " WHERE tipo = 'fatura' AND id IN ("
        "  SELECT lancamento_id FROM faturas"
        "  WHERE lancamento_id IS NOT NULL AND pagamento_lancamento_id IS NULL)")
    con.execute(
        "UPDATE lancamentos SET valor_centavos = ("
        " SELECT p.valor_centavos FROM faturas f JOIN lancamentos p"
        "  ON p.id = f.pagamento_lancamento_id WHERE f.lancamento_id = lancamentos.id)"
        " WHERE tipo = 'fatura' AND id IN ("
        "  SELECT lancamento_id FROM faturas"
        "  WHERE lancamento_id IS NOT NULL AND pagamento_lancamento_id IS NOT NULL)")


def _migracao_12(con: sqlite3.Connection) -> None:
    """Titular do holerite (quem recebeu). Só a tela Holerites separa por titular; extrato, saldo e
    painel seguem juntos. A unicidade passa a ser (titular, competência, tipo). Os holerites
    existentes ficam com o titular 1 ('Eu'; o dono renomeia no banco, nenhum nome vai ao código).
    A tabela é recriada preservando os ids; os itens são copiados antes (o DROP do pai dispararia
    o ON DELETE CASCADE)."""
    con.execute("CREATE TABLE titulares (id INTEGER PRIMARY KEY, nome TEXT NOT NULL UNIQUE)")
    con.execute("INSERT INTO titulares (id, nome) VALUES (1, 'Eu')")
    con.execute("CREATE TEMP TABLE holerite_itens_bak AS SELECT * FROM holerite_itens")
    con.execute("DROP TABLE holerite_itens")
    con.execute("ALTER TABLE holerites RENAME TO holerites_old")
    con.execute(
        "CREATE TABLE holerites ("
        " id INTEGER PRIMARY KEY,"
        " uuid TEXT UNIQUE NOT NULL,"
        " conta_id INTEGER NOT NULL REFERENCES contas(id),"
        " titular_id INTEGER NOT NULL DEFAULT 1 REFERENCES titulares(id),"
        " competencia TEXT NOT NULL,"
        " tipo TEXT NOT NULL CHECK (tipo IN ('adiantamento','mensal')),"
        " empresa TEXT,"
        " total_vencimentos_centavos INTEGER NOT NULL,"
        " total_descontos_centavos INTEGER NOT NULL,"
        " liquido_centavos INTEGER NOT NULL,"
        " arquivo_hash TEXT NOT NULL,"
        " arquivo_nome TEXT,"
        " lancamento_id INTEGER REFERENCES lancamentos(id),"
        " criado_em TEXT NOT NULL,"
        " UNIQUE (titular_id, competencia, tipo))"
    )
    con.execute(
        "INSERT INTO holerites (id, uuid, conta_id, titular_id, competencia, tipo, empresa,"
        " total_vencimentos_centavos, total_descontos_centavos, liquido_centavos, arquivo_hash,"
        " arquivo_nome, lancamento_id, criado_em)"
        " SELECT id, uuid, conta_id, 1, competencia, tipo, empresa, total_vencimentos_centavos,"
        " total_descontos_centavos, liquido_centavos, arquivo_hash, arquivo_nome, lancamento_id,"
        " criado_em FROM holerites_old")
    con.execute("DROP TABLE holerites_old")
    con.execute("CREATE UNIQUE INDEX ux_holerites_lancamento ON holerites(lancamento_id)"
                " WHERE lancamento_id IS NOT NULL")
    con.execute(
        "CREATE TABLE holerite_itens ("
        " id INTEGER PRIMARY KEY,"
        " uuid TEXT UNIQUE NOT NULL,"
        " holerite_id INTEGER NOT NULL REFERENCES holerites(id) ON DELETE CASCADE,"
        " ordem INTEGER NOT NULL,"
        " codigo TEXT,"
        " descricao TEXT NOT NULL,"
        " referencia TEXT,"
        " natureza TEXT NOT NULL CHECK (natureza IN ('provento','desconto')),"
        " valor_centavos INTEGER NOT NULL,"
        " categoria_id INTEGER REFERENCES categorias(id))"
    )
    con.execute("INSERT INTO holerite_itens SELECT * FROM holerite_itens_bak")
    con.execute("DROP TABLE holerite_itens_bak")
    con.execute("CREATE INDEX idx_holerite_itens_holerite ON holerite_itens(holerite_id)")


def _migracao_13(con: sqlite3.Connection) -> None:
    """Fila de faturas de cartão encontradas no Gmail, aguardando revisão do dono."""
    con.execute(
        "CREATE TABLE fila_faturas ("
        " id INTEGER PRIMARY KEY,"
        " gmail_msg_id TEXT NOT NULL,"
        " anexo_id TEXT NOT NULL,"
        " emissor TEXT,"
        " cartao_final TEXT,"
        " vencimento TEXT,"
        " pdf_hash TEXT NOT NULL,"
        " estado TEXT NOT NULL DEFAULT 'pendente'"
        " CHECK (estado IN ('pendente','pulada','importada')),"
        " criado_em TEXT NOT NULL,"
        " UNIQUE (gmail_msg_id, anexo_id))"
    )
    con.execute("CREATE INDEX idx_fila_faturas_estado ON fila_faturas(estado)")


def _migracao_14(con: sqlite3.Connection) -> None:
    """Senhas de PDF de fatura por cartão, cifradas (AES-GCM); a chave fica fora do banco."""
    con.execute(
        "CREATE TABLE senhas_pdf ("
        " id INTEGER PRIMARY KEY,"
        " emissor TEXT NOT NULL,"
        " cartao_final TEXT NOT NULL,"
        " nonce BLOB NOT NULL,"
        " cifra BLOB NOT NULL,"
        " criado_em TEXT NOT NULL,"
        " UNIQUE (emissor, cartao_final))"
    )


def _migracao_15(con: sqlite3.Connection) -> None:
    """Investimentos (extrato da corretora): módulo independente das contas e lançamentos."""
    con.execute(
        "CREATE TABLE inv_importacoes ("
        " id INTEGER PRIMARY KEY,"
        " arquivo_nome TEXT NOT NULL,"
        " conta_corretora TEXT NOT NULL,"
        " periodo_inicio TEXT NOT NULL,"
        " periodo_fim TEXT NOT NULL,"
        " total_lidos INTEGER NOT NULL,"
        " total_novos INTEGER NOT NULL,"
        " criado_em TEXT NOT NULL)"
    )
    con.execute(
        "CREATE TABLE inv_lancamentos ("
        " id INTEGER PRIMARY KEY,"
        " uuid TEXT UNIQUE NOT NULL,"
        " conta_corretora TEXT NOT NULL,"
        " data TEXT NOT NULL,"
        " data_liquidacao TEXT NOT NULL,"
        " descricao TEXT NOT NULL,"
        " valor_centavos INTEGER NOT NULL,"
        " saldo_centavos INTEGER NOT NULL,"
        " categoria TEXT NOT NULL CHECK (categoria IN"
        " ('aporte','resgate','day_trade','custos','ativos','proventos','outros')),"
        " ordem INTEGER NOT NULL,"
        " chave TEXT UNIQUE NOT NULL,"
        " importacao_id INTEGER NOT NULL REFERENCES inv_importacoes(id))"
    )
    con.execute("CREATE INDEX idx_inv_lancamentos_data ON inv_lancamentos(data, ordem)")


def _migracao_16(con: sqlite3.Connection) -> None:
    """Posição de custódia da B3: um retrato por data e conta (reimportar a mesma data substitui)."""
    con.execute(
        "CREATE TABLE inv_posicoes ("
        " id INTEGER PRIMARY KEY,"
        " data TEXT NOT NULL,"
        " conta_corretora TEXT NOT NULL,"
        " codigo TEXT NOT NULL,"
        " produto TEXT NOT NULL,"
        " classe TEXT NOT NULL,"
        " quantidade REAL NOT NULL,"
        " preco_centavos INTEGER NOT NULL,"
        " valor_centavos INTEGER NOT NULL,"
        " criado_em TEXT NOT NULL,"
        " UNIQUE (data, conta_corretora, codigo))"
    )


def _migracao_17(con: sqlite3.Connection) -> None:
    """Notas de negociação da corretora (só números, data, negócios e totais; sem dados pessoais)."""
    con.execute(
        "CREATE TABLE inv_notas ("
        " id INTEGER PRIMARY KEY,"
        " numero TEXT NOT NULL,"
        " data TEXT NOT NULL,"
        " ajuste_day_trade_centavos INTEGER NOT NULL,"
        " custos_centavos INTEGER NOT NULL,"
        " irrf_centavos INTEGER NOT NULL,"
        " liquido_centavos INTEGER NOT NULL,"
        " criado_em TEXT NOT NULL,"
        " UNIQUE (numero, data))"
    )
    con.execute(
        "CREATE TABLE inv_notas_negocios ("
        " id INTEGER PRIMARY KEY,"
        " nota_id INTEGER NOT NULL REFERENCES inv_notas(id) ON DELETE CASCADE,"
        " ordem INTEGER NOT NULL,"
        " lado TEXT NOT NULL CHECK (lado IN ('C','V')),"
        " mercadoria TEXT NOT NULL,"
        " vencimento TEXT NOT NULL,"
        " quantidade INTEGER NOT NULL,"
        " preco_centavos INTEGER NOT NULL,"
        " tipo TEXT NOT NULL,"
        " valor_centavos INTEGER NOT NULL,"
        " taxa_centavos INTEGER NOT NULL)"
    )
    con.execute("CREATE INDEX idx_inv_notas_data ON inv_notas(data)")


def _migracao_18(con: sqlite3.Connection) -> None:
    """Notas de ações (Bovespa): tipo da nota, valor líquido das operações e data de liquidação."""
    con.execute("ALTER TABLE inv_notas ADD COLUMN tipo TEXT NOT NULL DEFAULT 'bmf'")
    con.execute("ALTER TABLE inv_notas ADD COLUMN operacoes_centavos INTEGER NOT NULL DEFAULT 0")
    con.execute("ALTER TABLE inv_notas ADD COLUMN data_liquidacao TEXT")


def _migracao_19(con: sqlite3.Connection) -> None:
    """Notas de ações: o IRRF de até R$ 1,00 não é descontado; devolve o valor aos custos."""
    con.execute("UPDATE inv_notas SET custos_centavos = custos_centavos + irrf_centavos,"
                " irrf_centavos = 0 WHERE tipo = 'bovespa' AND irrf_centavos BETWEEN -100 AND -1")


def _migracao_20(con: sqlite3.Connection) -> None:
    """Movimentação da B3: liquidações e proventos por ativo (reimportar não duplica)."""
    con.execute(
        "CREATE TABLE inv_movimentacoes ("
        " id INTEGER PRIMARY KEY,"
        " data TEXT NOT NULL,"
        " entrada INTEGER NOT NULL,"
        " tipo TEXT NOT NULL,"
        " codigo TEXT NOT NULL,"
        " produto TEXT NOT NULL,"
        " instituicao TEXT NOT NULL,"
        " quantidade REAL NOT NULL,"
        " preco_centavos INTEGER,"
        " valor_centavos INTEGER,"
        " chave TEXT UNIQUE NOT NULL,"
        " criado_em TEXT NOT NULL)"
    )
    con.execute("CREATE INDEX idx_inv_movimentacoes_data ON inv_movimentacoes(data)")


def _migracao_21(con: sqlite3.Connection) -> None:
    """Pares fatura x pagamento desfeitos pelo dono: o casamento automático não os refaz."""
    con.execute(
        "CREATE TABLE faturas_pagamentos_recusados ("
        " fatura_id INTEGER NOT NULL REFERENCES faturas(id) ON DELETE CASCADE,"
        " lancamento_id INTEGER NOT NULL REFERENCES lancamentos(id) ON DELETE CASCADE,"
        " PRIMARY KEY (fatura_id, lancamento_id))")


def _migracao_22(con: sqlite3.Connection) -> None:
    """Holerite de 13º salário e recibo de férias: o CHECK do tipo aceita 'decimo_terceiro' e
    'ferias'; `data_prevista` guarda a data de pagamento lida do documento (férias: antes do
    gozo), que vale no lugar do dia configurado. Recriação como na v12 (itens copiados antes)."""
    con.execute("CREATE TEMP TABLE holerite_itens_bak AS SELECT * FROM holerite_itens")
    con.execute("DROP TABLE holerite_itens")
    con.execute("ALTER TABLE holerites RENAME TO holerites_old")
    con.execute(
        "CREATE TABLE holerites ("
        " id INTEGER PRIMARY KEY,"
        " uuid TEXT UNIQUE NOT NULL,"
        " conta_id INTEGER NOT NULL REFERENCES contas(id),"
        " titular_id INTEGER NOT NULL DEFAULT 1 REFERENCES titulares(id),"
        " competencia TEXT NOT NULL,"
        " tipo TEXT NOT NULL CHECK (tipo IN ('adiantamento','mensal','decimo_terceiro','ferias')),"
        " empresa TEXT,"
        " total_vencimentos_centavos INTEGER NOT NULL,"
        " total_descontos_centavos INTEGER NOT NULL,"
        " liquido_centavos INTEGER NOT NULL,"
        " arquivo_hash TEXT NOT NULL,"
        " arquivo_nome TEXT,"
        " lancamento_id INTEGER REFERENCES lancamentos(id),"
        " criado_em TEXT NOT NULL,"
        " data_prevista TEXT,"
        " UNIQUE (titular_id, competencia, tipo))"
    )
    con.execute(
        "INSERT INTO holerites (id, uuid, conta_id, titular_id, competencia, tipo, empresa,"
        " total_vencimentos_centavos, total_descontos_centavos, liquido_centavos, arquivo_hash,"
        " arquivo_nome, lancamento_id, criado_em)"
        " SELECT id, uuid, conta_id, titular_id, competencia, tipo, empresa,"
        " total_vencimentos_centavos, total_descontos_centavos, liquido_centavos, arquivo_hash,"
        " arquivo_nome, lancamento_id, criado_em FROM holerites_old")
    con.execute("DROP TABLE holerites_old")
    con.execute("CREATE UNIQUE INDEX ux_holerites_lancamento ON holerites(lancamento_id)"
                " WHERE lancamento_id IS NOT NULL")
    con.execute(
        "CREATE TABLE holerite_itens ("
        " id INTEGER PRIMARY KEY,"
        " uuid TEXT UNIQUE NOT NULL,"
        " holerite_id INTEGER NOT NULL REFERENCES holerites(id) ON DELETE CASCADE,"
        " ordem INTEGER NOT NULL,"
        " codigo TEXT,"
        " descricao TEXT NOT NULL,"
        " referencia TEXT,"
        " natureza TEXT NOT NULL CHECK (natureza IN ('provento','desconto')),"
        " valor_centavos INTEGER NOT NULL,"
        " categoria_id INTEGER REFERENCES categorias(id))"
    )
    con.execute("INSERT INTO holerite_itens SELECT * FROM holerite_itens_bak")
    con.execute("DROP TABLE holerite_itens_bak")
    con.execute("CREATE INDEX idx_holerite_itens_holerite ON holerite_itens(holerite_id)")


def _migracao_23(con: sqlite3.Connection) -> None:
    """Lançamentos da corretora em "outros" passam de novo pelo classificador: PIX, TED, DOC e
    depósito são aporte ou resgate (antes contavam como ganho); multa por saldo devedor é custo."""
    from app.dominio.investimentos import classificar  # import tardio: o domínio importa este módulo
    linhas = con.execute(
        "SELECT id, descricao, valor_centavos FROM inv_lancamentos WHERE categoria = 'outros'").fetchall()
    for id_, descricao, valor in linhas:
        if (nova := classificar(descricao, int(valor))) != "outros":
            con.execute("UPDATE inv_lancamentos SET categoria = ? WHERE id = ?", (nova, id_))


MIGRACOES: list[Callable[[sqlite3.Connection], None]] = [
    _migracao_1, _migracao_2, _migracao_3, _migracao_4, _migracao_5, _migracao_6,
    _migracao_7, _migracao_8, _migracao_9, _migracao_10, _migracao_11, _migracao_12,
    _migracao_13, _migracao_14, _migracao_15,
    _migracao_16, _migracao_17, _migracao_18, _migracao_19, _migracao_20,
    _migracao_21, _migracao_22, _migracao_23,
]


def sem_acento(texto: str | None) -> str:
    """Minúsculas e sem acentos (busca insensível a caixa e acento)."""
    base = unicodedata.normalize("NFKD", (texto or "").casefold())
    return "".join(c for c in base if not unicodedata.combining(c))


def conectar(caminho: Path | str | None = None) -> sqlite3.Connection:
    destino = config.DB_PATH if caminho is None else caminho
    if destino != ":memory:":
        Path(destino).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(destino), check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.create_function("sem_acento", 1, sem_acento, deterministic=True)
    return con


def migrar(con: sqlite3.Connection) -> None:
    """Aplica migrações pendentes, cada uma atomicamente; idempotente."""
    versao = con.execute("PRAGMA user_version").fetchone()[0]
    for numero in range(versao, len(MIGRACOES)):
        try:
            con.execute("BEGIN")
            MIGRACOES[numero](con)
            con.execute(f"PRAGMA user_version = {numero + 1}")
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise


@contextmanager
def transacao(con: sqlite3.Connection) -> Iterator[None]:
    """BEGIN IMMEDIATE; COMMIT em sucesso; ROLLBACK e re-raise em exceção.

    IMMEDIATE pega o lock de escrita já no início: escritores concorrentes esperam o
    busy timeout em vez de falhar com "database is locked" ao promover leitura em escrita."""
    con.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    else:
        con.execute("COMMIT")
