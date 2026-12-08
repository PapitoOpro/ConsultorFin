"""Acesso a dados de investimentos (sem commit: a transação é do chamador)."""
import sqlite3
import uuid


def criar_importacao(con: sqlite3.Connection, *, arquivo_nome: str, conta_corretora: str,
                     periodo_inicio: str, periodo_fim: str, total_lidos: int, total_novos: int,
                     criado_em: str) -> int:
    cur = con.execute(
        "INSERT INTO inv_importacoes (arquivo_nome, conta_corretora, periodo_inicio, periodo_fim,"
        " total_lidos, total_novos, criado_em) VALUES (?,?,?,?,?,?,?)",
        (arquivo_nome, conta_corretora, periodo_inicio, periodo_fim, total_lidos, total_novos,
         criado_em))
    return int(cur.lastrowid)


def atualizar_total_novos(con: sqlite3.Connection, importacao_id: int, total_novos: int) -> None:
    con.execute("UPDATE inv_importacoes SET total_novos = ? WHERE id = ?",
                (total_novos, importacao_id))


def inserir_lancamento(con: sqlite3.Connection, *, conta_corretora: str, data: str,
                       data_liquidacao: str, descricao: str, valor_centavos: int,
                       saldo_centavos: int, categoria: str, ordem: int, chave: str,
                       importacao_id: int) -> bool:
    """True se inseriu; False se a chave já existia (reimportação)."""
    cur = con.execute(
        "INSERT OR IGNORE INTO inv_lancamentos (uuid, conta_corretora, data, data_liquidacao,"
        " descricao, valor_centavos, saldo_centavos, categoria, ordem, chave, importacao_id)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (str(uuid.uuid4()), conta_corretora, data, data_liquidacao, descricao, valor_centavos,
         saldo_centavos, categoria, ordem, chave, importacao_id))
    return cur.rowcount == 1


def todos(con: sqlite3.Connection) -> list[sqlite3.Row]:
    """Todos os lançamentos em ordem cronológica."""
    return con.execute("SELECT * FROM inv_lancamentos ORDER BY data, ordem, id").fetchall()


def listar(con: sqlite3.Connection, categoria: str | None = None, mes: str | None = None,
           limite: int = 500) -> list[sqlite3.Row]:
    """Mais recentes primeiro; `mes` no formato AAAA-MM."""
    onde: list[str] = []
    params: list[object] = []
    if categoria:
        onde.append("categoria = ?")
        params.append(categoria)
    if mes:
        onde.append("substr(data, 1, 7) = ?")
        params.append(mes)
    sql = "SELECT * FROM inv_lancamentos" + (" WHERE " + " AND ".join(onde) if onde else "")
    return con.execute(sql + " ORDER BY data DESC, ordem DESC, id DESC LIMIT ?",
                       (*params, limite)).fetchall()


def listar_importacoes(con: sqlite3.Connection, limite: int = 10) -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM inv_importacoes ORDER BY id DESC LIMIT ?",
                       (limite,)).fetchall()


def substituir_posicao(con: sqlite3.Connection, *, data: str, conta_corretora: str,
                       ativos: list[tuple[str, str, str, float, int, int]], criado_em: str) -> None:
    """Troca o retrato da data/conta. `ativos`: (codigo, produto, classe, quantidade, preco, valor)."""
    con.execute("DELETE FROM inv_posicoes WHERE data = ? AND conta_corretora = ?",
                (data, conta_corretora))
    con.executemany(
        "INSERT INTO inv_posicoes (data, conta_corretora, codigo, produto, classe, quantidade,"
        " preco_centavos, valor_centavos, criado_em) VALUES (?,?,?,?,?,?,?,?,?)",
        [(data, conta_corretora, *a, criado_em) for a in ativos])


def ultima_posicao(con: sqlite3.Connection) -> list[sqlite3.Row]:
    """Ativos do retrato mais recente (maior valor primeiro)."""
    return con.execute(
        "SELECT * FROM inv_posicoes WHERE data = (SELECT MAX(data) FROM inv_posicoes)"
        " ORDER BY valor_centavos DESC, codigo").fetchall()


def datas_de_posicao(con: sqlite3.Connection) -> list[sqlite3.Row]:
    return con.execute("SELECT data, SUM(valor_centavos) AS total_centavos FROM inv_posicoes"
                       " GROUP BY data ORDER BY data").fetchall()


def inserir_movimentacao(con: sqlite3.Connection, *, data: str, entrada: bool, tipo: str, codigo: str,
                         produto: str, instituicao: str, quantidade: float, preco_centavos: int | None,
                         valor_centavos: int | None, chave: str, criado_em: str) -> bool:
    """True se inseriu; False se a chave já existia (reimportação)."""
    cur = con.execute(
        "INSERT OR IGNORE INTO inv_movimentacoes (data, entrada, tipo, codigo, produto, instituicao,"
        " quantidade, preco_centavos, valor_centavos, chave, criado_em) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (data, int(entrada), tipo, codigo, produto, instituicao, quantidade, preco_centavos,
         valor_centavos, chave, criado_em))
    return cur.rowcount == 1


def movimentacoes_desde(con: sqlite3.Connection, data: str | None) -> list[sqlite3.Row]:
    """Movimentações a partir de `data` (todas, se None), em ordem cronológica."""
    return con.execute("SELECT * FROM inv_movimentacoes WHERE data >= ? ORDER BY data, id",
                       (data or "",)).fetchall()


def classe_conhecida(con: sqlite3.Connection, codigo: str) -> str | None:
    """Classe do ativo no retrato mais recente em que ele apareceu."""
    r = con.execute("SELECT classe FROM inv_posicoes WHERE codigo = ? ORDER BY data DESC LIMIT 1",
                    (codigo,)).fetchone()
    return None if r is None else str(r["classe"])


def ultima_data_movimentacao(con: sqlite3.Connection) -> str | None:
    """Até quando a movimentação da B3 importada vai (maior data gravada)."""
    r = con.execute("SELECT MAX(data) FROM inv_movimentacoes").fetchone()
    return None if r is None or r[0] is None else str(r[0])


def produtos_conhecidos(con: sqlite3.Connection) -> dict[str, str]:
    """Código → nome do produto, de todas as movimentações e posições da B3."""
    linhas = con.execute("SELECT codigo, produto FROM inv_posicoes UNION SELECT codigo, produto"
                         " FROM inv_movimentacoes").fetchall()
    return {str(l["codigo"]): str(l["produto"]) for l in linhas}
