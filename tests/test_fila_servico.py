"""Serviço da fila de faturas do Gmail (cliente falso, dados inventados)."""
import hashlib
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from app.dominio import fila_faturas as svc
from app.gmail.cliente import Anexo, Mensagem
from app.repo import fila_faturas as repo
from app.repo.contas import criar_conta

AGORA = datetime(2026, 11, 3, 10, 0, 0)
PDF = b"%PDF-1.4 conteudo ficticio"


class ClienteFalso:
    def __init__(self, mensagens: list[Mensagem], arquivos: dict[str, bytes]) -> None:
        self.mensagens, self.arquivos = mensagens, arquivos
        self.baixados: list[str] = []

    def buscar(self, de: date, ate: date, limite: int = 50,
               remetentes_termos: tuple[str, ...] = ()) -> list[Mensagem]:
        self.termos = remetentes_termos
        return self.mensagens

    def baixar_anexo(self, mensagem_id: str, anexo_id: str) -> bytes:
        self.baixados.append(anexo_id)
        return self.arquivos[anexo_id]


def _msg(mid: str = "m1", anexos: tuple[Anexo, ...] = (Anexo("a1", "f.pdf", 100),),
         de: str = "Nubank <no-reply@nubank.com.br>",
         assunto: str = "Fatura final 1234 vencimento 05/11/2026") -> Mensagem:
    return Mensagem(mid, de, assunto, "", anexos)


def _buscar(con, cliente, tmp_path: Path, agora: datetime = AGORA) -> svc.ResumoBusca:
    return svc.buscar_para_fila(con, cliente, date(2026, 11, 1), date(2026, 12, 1), agora, tmp_path)


def _fatura(con, conta: int, h: str, final: str, venc: str) -> None:
    con.execute("UPDATE contas SET final_numero = ? WHERE id = ?", (final, conta))
    con.execute(
        "INSERT INTO faturas (uuid, conta_id, competencia, data_vencimento,"
        " total_impresso_centavos, total_calculado_centavos, arquivo_hash, criado_em)"
        " VALUES (?,?,?,?,0,0,?,?)",
        (f"u-{h[:6]}", conta, venc[:7], venc, h, "2026-01-01T00:00:00"))
    con.commit()


def _conta(con) -> int:
    return criar_conta(con, "Cartao", "cartao", saldo_inicial_centavos=0,
                       data_saldo_inicial="2026-01-01")


def test_busca_enfileira_pdf_valido(con, tmp_path) -> None:
    r = _buscar(con, ClienteFalso([_msg()], {"a1": PDF}), tmp_path)
    assert (r.encontradas, r.novas, r.ja_na_fila, r.ja_importadas, r.ignoradas) == (1, 1, 0, 0, 0)
    item = repo.listar_pendentes(con)[0]
    assert (item["emissor"], item["cartao_final"], item["vencimento"]) == ("Nubank", "1234", "2026-11-05")
    assert item["pdf_hash"] == hashlib.sha256(PDF).hexdigest()
    assert (tmp_path / f"{item['id']}.pdf").read_bytes() == PDF


def test_ignora_nao_pdf_e_acima_de_5mb(con, tmp_path) -> None:
    anexos = (Anexo("a1", "x.png", 10), Anexo("a2", "grande.pdf", 5 * 1024 * 1024 + 1),
              Anexo("a3", "falso.pdf", 10))
    cli = ClienteFalso([_msg(anexos=anexos)], {"a3": b"nao e pdf"})
    r = _buscar(con, cli, tmp_path)
    assert (r.novas, r.ignoradas) == (0, 3)
    assert cli.baixados == ["a3"]
    assert repo.listar_pendentes(con) == []
    assert list(tmp_path.iterdir()) == []


def test_dois_pdfs_na_mesma_mensagem(con, tmp_path) -> None:
    anexos = (Anexo("a1", "a.pdf", 10), Anexo("a2", "b.PDF", 10))
    r = _buscar(con, ClienteFalso([_msg(anexos=anexos)], {"a1": PDF, "a2": PDF + b"2"}), tmp_path)
    assert r.novas == 2
    assert len(list(tmp_path.glob("*.pdf"))) == 2


def test_busca_repetida_nao_duplica_nem_rebaixa_estado(con, tmp_path) -> None:
    cli = ClienteFalso([_msg()], {"a1": PDF})
    _buscar(con, cli, tmp_path)
    item = repo.listar_pendentes(con)[0]
    repo.definir_estado(con, int(item["id"]), "pulada")
    con.commit()
    r = _buscar(con, cli, tmp_path)
    assert (r.novas, r.ja_na_fila) == (0, 1)
    assert cli.baixados == ["a1"]
    assert repo.obter(con, int(item["id"]))["estado"] == "pulada"


def test_pulada_nao_volta_quando_gmail_troca_attachment_id(con, tmp_path) -> None:
    """O Gmail devolve um attachmentId novo a cada consulta; o partId não muda."""
    cli = ClienteFalso([_msg(anexos=(Anexo("a1", "f.pdf", 100, "1"),))], {"a1": PDF, "a2": PDF})
    _buscar(con, cli, tmp_path)
    item = repo.listar_pendentes(con)[0]
    repo.definir_estado(con, int(item["id"]), "pulada")
    con.commit()
    cli.mensagens = [_msg(anexos=(Anexo("a2", "f.pdf", 100, "1"),))]
    r = _buscar(con, cli, tmp_path)
    assert (r.novas, r.ja_na_fila) == (0, 1)
    assert cli.baixados == ["a1"]
    assert repo.listar_pendentes(con) == []


def test_linha_antiga_com_attachment_id_casa_pelo_hash_e_e_corrigida(con, tmp_path) -> None:
    item_id = repo.inserir(con, gmail_msg_id="m1", anexo_id="antigo", emissor="Nubank",
                           cartao_final=None, vencimento=None,
                           pdf_hash=hashlib.sha256(PDF).hexdigest(), agora="2026-11-01T10:00:00")
    repo.definir_estado(con, item_id, "pulada")
    con.commit()
    cli = ClienteFalso([_msg(anexos=(Anexo("novo", "f.pdf", 100, "1"),))], {"novo": PDF})
    r = _buscar(con, cli, tmp_path)
    assert (r.novas, r.ja_na_fila) == (0, 1)
    assert repo.listar_pendentes(con) == []
    assert repo.obter(con, item_id)["anexo_id"] == "parte:1"
    _buscar(con, cli, tmp_path)
    assert cli.baixados == ["novo"]  # na segunda busca casa pela chave, sem baixar


def test_pendentes_repetidas_saem_da_fila(con, tmp_path) -> None:
    h = hashlib.sha256(PDF).hexdigest()

    def mk(anexo: str) -> int:
        i = repo.inserir(con, gmail_msg_id="m1", anexo_id=anexo, emissor="Nubank",
                         cartao_final=None, vencimento=None, pdf_hash=h,
                         agora="2026-11-02T10:00:00")
        (tmp_path / f"{i}.pdf").write_bytes(PDF)
        return i

    primeira, segunda, terceira = mk("x1"), mk("x2"), mk("x3")
    con.commit()
    assert svc.remover_repetidas(con, tmp_path) == 2
    assert [int(i["id"]) for i in repo.listar_pendentes(con)] == [primeira]
    repo.definir_estado(con, primeira, "pulada")
    mk("x4")
    con.commit()
    assert svc.remover_repetidas(con, tmp_path) == 1
    assert repo.listar_pendentes(con) == []
    assert not (tmp_path / f"{segunda}.pdf").exists() and not (tmp_path / f"{terceira}.pdf").exists()


def test_ja_importada_por_hash(con, tmp_path) -> None:
    _fatura(con, _conta(con), hashlib.sha256(PDF).hexdigest(), "9999", "2026-01-10")
    r = _buscar(con, ClienteFalso([_msg()], {"a1": PDF}), tmp_path)
    assert (r.novas, r.ja_importadas) == (0, 1)
    assert len(repo.listar_pendentes(con)) == 1


def test_ja_importada_por_final_e_vencimento(con) -> None:
    _fatura(con, _conta(con), "hh1", "1234", "2026-11-05")

    def mk(final, venc, h):
        i = repo.inserir(con, gmail_msg_id=h, anexo_id="a", emissor="X", cartao_final=final,
                         vencimento=venc, pdf_hash=h, agora="2026-11-03T10:00:00")
        return repo.obter(con, i)

    assert svc.ja_importada(con, mk("1234", "2026-11-05", "n1"))
    assert not svc.ja_importada(con, mk("1234", "2026-12-05", "n2"))
    assert not svc.ja_importada(con, mk(None, "2026-11-05", "n3"))
    assert not svc.ja_importada(con, mk("1234", None, "n4"))


def test_campos_ausentes_viram_none(con, tmp_path) -> None:
    _buscar(con, ClienteFalso([_msg(assunto="Sua fatura")], {"a1": PDF}), tmp_path)
    item = repo.listar_pendentes(con)[0]
    assert item["cartao_final"] is None and item["vencimento"] is None


def test_remetente_desconhecido_e_ignorado(con, tmp_path) -> None:
    cli = ClienteFalso([_msg(de="x@spam.example")], {"a1": PDF})
    r = _buscar(con, cli, tmp_path)
    assert (r.encontradas, r.novas) == (1, 0) and cli.baixados == []


def test_expirar_apaga_linha_e_pdf_e_nova_busca_reenfileira(con, tmp_path) -> None:
    cli = ClienteFalso([_msg()], {"a1": PDF})
    _buscar(con, cli, tmp_path)
    item = repo.listar_pendentes(con)[0]
    assert svc.expirar(con, AGORA + timedelta(days=6), tmp_path) == 0
    assert svc.expirar(con, AGORA + timedelta(days=8), tmp_path) == 1
    assert repo.obter(con, int(item["id"])) is None
    r = _buscar(con, cli, tmp_path, AGORA + timedelta(days=8))
    assert r.novas == 1 and len(repo.listar_pendentes(con)) == 1


def test_expirar_nao_ressuscita_pulada(con, tmp_path) -> None:
    cli = ClienteFalso([_msg()], {"a1": PDF})
    _buscar(con, cli, tmp_path)
    item = repo.listar_pendentes(con)[0]
    repo.definir_estado(con, int(item["id"]), "pulada")
    con.commit()
    assert svc.expirar(con, AGORA + timedelta(days=30), tmp_path) == 0
    r = _buscar(con, cli, tmp_path, AGORA + timedelta(days=30))
    assert r.novas == 0 and repo.obter(con, int(item["id"]))["estado"] == "pulada"


def test_pendente_sem_pdf_e_recuperada(con, tmp_path) -> None:
    cli = ClienteFalso([_msg()], {"a1": PDF})
    _buscar(con, cli, tmp_path)
    item = repo.listar_pendentes(con)[0]
    arq = tmp_path / f"{item['id']}.pdf"
    arq.unlink()
    r = _buscar(con, cli, tmp_path)
    assert (r.recuperadas, r.novas, r.ja_na_fila) == (1, 0, 0)
    assert arq.read_bytes() == PDF
    assert _buscar(con, cli, tmp_path).recuperadas == 0


def test_resumo_faturas_por_emissor_e_termos(con, tmp_path) -> None:
    cli = ClienteFalso([_msg(), _msg("m2", de="x@itau.exemplo.com"), _msg("m3", de="x@spam.example")],
                       {"a1": PDF})
    r = _buscar(con, cli, tmp_path)
    assert r.faturas == 2 and r.por_emissor == {"Nubank": 1, "Itaú": 1}
    assert "nubank" in cli.termos and "itau" in cli.termos


def test_limite_atingido_vem_do_cliente(con, tmp_path) -> None:
    cli = ClienteFalso([_msg()], {"a1": PDF})
    assert _buscar(con, cli, tmp_path).limite_atingido is False
    cli.ultima_busca_truncada = True
    assert _buscar(con, cli, tmp_path).limite_atingido is True


def test_pdf_enfileirado_so_dono_le(con, tmp_path) -> None:
    import os
    import stat
    if os.name == "nt":
        pytest.skip("permissões POSIX")
    d = tmp_path / "fila"
    _buscar(con, ClienteFalso([_msg()], {"a1": PDF}), d)
    item = repo.listar_pendentes(con)[0]
    assert stat.S_IMODE((d / f"{item['id']}.pdf").stat().st_mode) == 0o600
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert not (tmp_path / f"{item['id']}.pdf").exists()
    svc.descartar_pdf(tmp_path, int(item["id"]))  # idempotente


def test_falha_ao_gravar_pdf_desfaz_linha_e_arquivo(con, tmp_path, monkeypatch) -> None:
    def quebra(self, dados):
        raise OSError("disco cheio")

    monkeypatch.setattr(Path, "write_bytes", quebra)
    with pytest.raises(OSError, match="disco cheio"):
        _buscar(con, ClienteFalso([_msg()], {"a1": PDF}), tmp_path)
    assert repo.listar_pendentes(con) == []
    assert list(tmp_path.iterdir()) == []


def test_falha_no_commit_apos_gravar_remove_arquivo_e_linha(con, tmp_path, monkeypatch) -> None:
    class ConProxy:
        def __init__(self, real) -> None:
            self.real, self.falhou = real, False

        def commit(self) -> None:
            if not self.falhou and list(tmp_path.glob("*.pdf")):
                self.falhou = True
                raise sqlite3.OperationalError("commit falhou")
            self.real.commit()

        def __getattr__(self, nome):
            return getattr(self.real, nome)

    proxy = ConProxy(con)
    monkeypatch.setattr(svc, "descartar_pdf", svc.descartar_pdf)
    with pytest.raises(sqlite3.OperationalError):
        _buscar(proxy, ClienteFalso([_msg()], {"a1": PDF}), tmp_path)
    assert repo.listar_pendentes(con) == []
    assert list(tmp_path.iterdir()) == []


def test_falha_na_limpeza_nao_mascara_erro_original(con, tmp_path, monkeypatch) -> None:
    def quebra(self, dados):
        raise OSError("original")

    def limpeza(dir_fila, item_id):
        raise PermissionError("limpeza")

    monkeypatch.setattr(Path, "write_bytes", quebra)
    monkeypatch.setattr(svc, "descartar_pdf", limpeza)
    with pytest.raises(OSError, match="original"):
        _buscar(con, ClienteFalso([_msg()], {"a1": PDF}), tmp_path)
