"""O TR separado do Edital no banco e em disco (migração 0014, ADR 0048)."""

from __future__ import annotations

import hashlib
import time

import httpx
import psycopg
import pytest
from pdfs import edital, pagina, pdf
from test_pncp_arquivos_db import (  # noqa: F401 (fixture `atas`)
    COMPLETA,
    RESPOSTAS,
    SO_EDITAL,
    api,
    atas,
    web,
)

from pncp_ti.fontes import pncp_arquivos as arquivos
from pncp_ti.fontes import pncp_tr as t
from pncp_ti.fontes import pncp_tr_leitor as leitor
from pncp_ti.fontes.siga_csv import ErroValidacao
from pncp_ti.tr_arquivo import caminho_do_arquivo


@pytest.fixture(autouse=True)
def sem_pausa(monkeypatch):
    monkeypatch.setattr(t, "PAUSA", 0.0)


@pytest.fixture
async def edital_lido(conn_ingest, atas):  # noqa: F811
    """As atas do ARP e os documentos da R7.1 já carregados."""
    await arquivos.carregar(conn_ingest, api(RESPOSTAS), minutos=10)


def servidor(respostas: dict[str, bytes | Exception]):
    """Baixa o Edital pela URL; chave = sufixo `compras/ANO/SEQ/arquivos/N` da URL."""
    baixadas: list[str] = []

    async def baixar(url: str) -> bytes:
        baixadas.append(url)
        for sufixo, resposta in respostas.items():
            if url.endswith(sufixo):
                if isinstance(resposta, Exception):
                    raise resposta
                return resposta
        raise httpx.ConnectError("sem resposta combinada")

    baixar.baixadas = baixadas  # type: ignore[attr-defined]
    return baixar


async def ler(dados: bytes) -> leitor.Resultado:
    return leitor.localizar(dados)


EDITAL = edital()
PASTA_SEM_TR = pdf([pagina("Edital"), pagina("Clausula 1"), pagina("Clausula 2")])
URL_EDITAL_1 = "/compras/2024/175/arquivos/1"


async def estado(conn, compra=SO_EDITAL):
    return await (
        await conn.execute("SELECT * FROM pncp_tr WHERE compra = %s", (compra,))
    ).fetchone()


async def test_fila_so_traz_compras_sem_tr_proprio_e_com_edital(conn_ingest, edital_lido):
    fila = await t.pendentes(conn_ingest)
    assert [p.compra for p in fila] == [SO_EDITAL]  # COMPLETA tem TR; a outra não tem Edital
    # o Edital original primeiro, depois o mais recente
    assert [e.sequencial for e in fila[0].editais] == [1, 3]


async def test_carga_separa_o_tr_grava_o_pdf_e_a_web_le(
    conn_ingest, edital_lido, tmp_path, nome_banco_teste
):
    baixar = servidor({URL_EDITAL_1: EDITAL})
    contagens = await t.carregar(conn_ingest, baixar, ler, tmp_path, minutos=10)
    assert contagens["lidas"] == 1 and contagens["com_tr_separado"] == 1

    linha = await estado(conn_ingest)
    assert linha["situacao"] == "ok" and linha["origem"] == "paginas_do_pdf"
    assert (linha["pagina_inicial"], linha["pagina_final"], linha["total_paginas"]) == (6, 9, 12)
    assert linha["doc_sequencial"] == 1 and linha["versao"] == leitor.VERSAO
    arquivo = tmp_path / f"{linha['sha256']}.pdf"
    conteudo = arquivo.read_bytes()
    assert (
        hashlib.sha256(conteudo).hexdigest() == linha["sha256"] and len(conteudo) == linha["bytes"]
    )

    visto = await web(
        nome_banco_teste,
        "SELECT id_ata, sha256, formato, pagina_inicial, pagina_final FROM v_ata_tr "
        "ORDER BY id_ata",
    )
    assert visto == [("A3", linha["sha256"], "pdf", 6, 9)]


async def test_web_reader_le_so_a_view_e_nao_a_tabela(conn_ingest, edital_lido, nome_banco_teste):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        await web(nome_banco_teste, "SELECT * FROM pncp_tr")


async def test_compra_com_tr_proprio_nao_aparece_na_view_mesmo_com_linha_antiga(
    conn_ingest, edital_lido, tmp_path, nome_banco_teste
):
    await t.carregar(conn_ingest, servidor({URL_EDITAL_1: EDITAL}), ler, tmp_path, minutos=10)
    await conn_ingest.execute(
        "INSERT INTO pncp_arquivos (compra, sequencial, tipo, titulo, url) VALUES "
        "(%s, 9, 'Termo de Referência', 'TR', 'https://pncp.gov.br/pncp-api/v1/x')",
        (SO_EDITAL,),
    )
    await conn_ingest.commit()
    assert await web(nome_banco_teste, "SELECT * FROM v_ata_tr") == []


async def test_execucao_seguinte_nao_baixa_de_novo(conn_ingest, edital_lido, tmp_path):
    baixar = servidor({URL_EDITAL_1: EDITAL})
    await t.carregar(conn_ingest, baixar, ler, tmp_path, minutos=10)
    assert len(baixar.baixadas) == 1
    contagens = await t.carregar(conn_ingest, baixar, ler, tmp_path, minutos=10)
    assert contagens["pendentes"] == 0 and len(baixar.baixadas) == 1


async def test_retificacao_do_orgao_faz_reler_a_compra(conn_ingest, edital_lido, tmp_path):
    baixar = servidor({URL_EDITAL_1: EDITAL})
    await t.carregar(conn_ingest, baixar, ler, tmp_path, minutos=10)
    await conn_ingest.execute(
        "UPDATE pncp_arquivos SET publicado_em = now() WHERE compra = %s AND sequencial = 3",
        (SO_EDITAL,),
    )
    await conn_ingest.commit()
    assert [p.compra for p in await t.pendentes(conn_ingest)] == [SO_EDITAL]


async def test_regra_nova_reavalia_o_que_ja_foi_lido(conn_ingest, edital_lido, tmp_path):
    await t.carregar(conn_ingest, servidor({URL_EDITAL_1: EDITAL}), ler, tmp_path, minutos=10)
    await conn_ingest.execute("UPDATE pncp_tr SET versao = versao - 1")
    await conn_ingest.commit()
    assert len(await t.pendentes(conn_ingest)) == 1


async def test_nao_localizado_tenta_os_outros_editais_e_nao_se_repete(
    conn_ingest, edital_lido, tmp_path
):
    baixar = servidor(
        {
            URL_EDITAL_1: PASTA_SEM_TR,
            "/compras/2024/175/arquivos/3": EDITAL,  # a última retificação traz os anexos
            "/compras/2024/175/arquivos/2": PASTA_SEM_TR,
        }
    )
    await t.carregar(conn_ingest, baixar, ler, tmp_path, minutos=10)
    assert [u[-1] for u in baixar.baixadas] == ["1", "3"]  # parou no que deu certo
    assert (await estado(conn_ingest))["doc_sequencial"] == 3

    baixar2 = servidor(
        {URL_EDITAL_1: PASTA_SEM_TR, "/arquivos/3": PASTA_SEM_TR, "/arquivos/2": PASTA_SEM_TR}
    )
    await conn_ingest.execute("DELETE FROM pncp_tr")
    await t.carregar(conn_ingest, baixar2, ler, tmp_path, minutos=10)
    assert (await estado(conn_ingest))["situacao"] == "nao_localizado"
    assert await t.pendentes(conn_ingest) == []  # o mesmo Edital não é relido todo dia


async def test_falha_de_leitura_e_repetida_ate_o_limite(conn_ingest, edital_lido, tmp_path):
    corrompido = b"%PDF-1.4\nlixo"
    for _ in range(t.MAX_TENTATIVAS_FALHA):
        fila = await t.pendentes(conn_ingest)
        assert len(fila) == 1
        await t.carregar(
            conn_ingest,
            servidor(
                {"/arquivos/1": corrompido, "/arquivos/3": corrompido, "/arquivos/2": corrompido}
            ),
            ler,
            tmp_path,
            minutos=10,
        )
    linha = await estado(conn_ingest)
    assert linha["situacao"] == "falhou" and linha["tentativas"] == t.MAX_TENTATIVAS_FALHA
    assert await t.pendentes(conn_ingest) == []  # desiste até o Edital mudar


async def test_falha_de_rede_isolada_deixa_a_compra_para_depois(conn_ingest, edital_lido, tmp_path):
    # uma 2ª compra sem TR para que a falha de uma não passe de 50%
    await conn_ingest.execute(
        "UPDATE pncp_arquivos SET tipo = 'Edital' WHERE compra = %s AND sequencial = 1", (COMPLETA,)
    )
    await conn_ingest.execute(
        "DELETE FROM pncp_arquivos WHERE compra = %s AND tipo = 'Termo de Referência'", (COMPLETA,)
    )
    await conn_ingest.commit()
    baixar = servidor(
        {"/compras/2026/19022/arquivos/1": EDITAL, "/compras/2024/175/arquivos/1": EDITAL}
    )
    fila = await t.pendentes(conn_ingest)
    assert len(fila) == 2
    baixar2 = servidor(
        {
            "/compras/2026/19022/arquivos/1": EDITAL,
            "/compras/2024/175/arquivos/1": httpx.ReadTimeout("lento"),
            "/compras/2024/175/arquivos/3": httpx.ReadTimeout("lento"),
        }
    )
    contagens = await t.carregar(conn_ingest, baixar2, ler, tmp_path, minutos=10)
    assert contagens["lidas"] == 1 and contagens["falhas_rede"] == 1
    assert await estado(conn_ingest) is None  # nada gravado: volta na próxima
    assert [p.compra for p in await t.pendentes(conn_ingest)][0] == SO_EDITAL
    del baixar


async def test_falha_geral_de_rede_nao_publica_nada(conn_ingest, edital_lido, tmp_path):
    baixar = servidor({"/arquivos/1": httpx.ConnectError("fora")})
    with pytest.raises(ErroValidacao):
        await t.carregar(conn_ingest, baixar, ler, tmp_path, minutos=10)
    carga = await (
        await conn_ingest.execute(
            "SELECT status, erro_tipo FROM cargas WHERE fonte = %s", (t.FONTE,)
        )
    ).fetchone()
    assert carga == {"status": "falhou", "erro_tipo": "rede"}
    assert await estado(conn_ingest) is None


async def test_arquivo_grande_demais_vira_situacao(conn_ingest, edital_lido, tmp_path):
    async def baixar(url: str) -> bytes:
        raise t.ArquivoGrande

    await t.carregar(conn_ingest, baixar, ler, tmp_path, minutos=10)
    assert (await estado(conn_ingest))["situacao"] == "grande_demais"


async def test_arquivo_orfao_e_removido_so_depois_do_commit(conn_ingest, edital_lido, tmp_path):
    await t.carregar(conn_ingest, servidor({URL_EDITAL_1: EDITAL}), ler, tmp_path, minutos=10)
    antigo = (await estado(conn_ingest))["sha256"]
    sobra = tmp_path / ("a" * 64 + ".pdf")
    sobra.write_bytes(b"%PDF-1.4 orfao")
    tmp_recente = tmp_path / ".x.tmp"
    tmp_recente.write_bytes(b"x")
    tmp_velho = tmp_path / ".y.tmp"
    tmp_velho.write_bytes(b"y")
    import os

    os.utime(tmp_velho, (time.time() - 7200, time.time() - 7200))

    novo = pdf(
        [
            pagina("Edital de pregao eletronico"),
            pagina("Clausulas gerais da licitacao"),
            pagina("TERMO DE REFERENCIA", "Objeto da contratacao"),
            pagina("Especificacoes tecnicas do objeto"),
        ]
    )
    await conn_ingest.execute("UPDATE pncp_tr SET versao = 0")
    await conn_ingest.commit()
    await t.carregar(conn_ingest, servidor({URL_EDITAL_1: novo}), ler, tmp_path, minutos=10)
    atual = (await estado(conn_ingest))["sha256"]
    assert atual != antigo
    nomes = {p.name for p in tmp_path.iterdir()}
    assert f"{atual}.pdf" in nomes and f"{antigo}.pdf" not in nomes
    assert sobra.name not in nomes and tmp_velho.name not in nomes and tmp_recente.name in nomes


async def test_orcamento_de_tempo_para_a_coleta(conn_ingest, edital_lido, tmp_path):
    relogio = iter([0.0, 10_000.0, 10_000.0, 10_000.0])
    fila = await t.pendentes(conn_ingest)
    coleta = await t.coletar(
        fila,
        servidor({URL_EDITAL_1: EDITAL}),
        ler,
        tmp_path,
        minutos=1,
        relogio=lambda: next(relogio),
    )
    assert coleta.avaliadas == {} and coleta.pendentes == 1


async def test_compra_que_sai_da_base_leva_a_linha_junto(conn_ingest, edital_lido, tmp_path):
    await t.carregar(conn_ingest, servidor({URL_EDITAL_1: EDITAL}), ler, tmp_path, minutos=10)
    await conn_ingest.execute("DELETE FROM atas WHERE id_origem = 'A3'")
    await conn_ingest.execute("SELECT atualizar_busca()")
    await conn_ingest.commit()
    await arquivos.carregar(conn_ingest, api(RESPOSTAS), minutos=10)
    assert await estado(conn_ingest) is None
    await t.carregar(conn_ingest, servidor({}), ler, tmp_path, minutos=10)
    assert not list(tmp_path.glob("*.pdf"))  # o arquivo ficou sem dono e foi removido


async def test_carga_nao_entra_no_rodape(conn_ingest, edital_lido, tmp_path, nome_banco_teste):
    await t.carregar(conn_ingest, servidor({URL_EDITAL_1: EDITAL}), ler, tmp_path, minutos=10)
    assert (t.FONTE,) not in await web(nome_banco_teste, "SELECT fonte FROM v_cargas_web")


def test_caminho_do_arquivo_recusa_hash_e_formato_invalidos(tmp_path):
    assert caminho_do_arquivo(tmp_path, "a" * 64, "pdf") == tmp_path / ("a" * 64 + ".pdf")
    for sha, formato in (
        ("../" + "a" * 61, "pdf"),
        ("A" * 64, "pdf"),
        ("a" * 64, "exe"),
        ("a", "pdf"),
    ):
        with pytest.raises(ValueError):
            caminho_do_arquivo(tmp_path, sha, formato)


async def test_leitura_isolada_completa(conn_ingest, edital_lido, tmp_path):
    """Caminho real: subprocesso do leitor, sem simulação."""
    await t.carregar(conn_ingest, servidor({URL_EDITAL_1: EDITAL}), t._ler_isolado, tmp_path, 10)
    assert (await estado(conn_ingest))["situacao"] == "ok"
