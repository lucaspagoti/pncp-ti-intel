"""Documentos do PRODERJ e ata gêmea no PNCP no banco (migração 0015, ADR 0049)."""

from dataclasses import replace
from uuid import uuid4

import psycopg
import pytest
import web_dados
from proderj_dados import CASOS_CHAVE, NODE, PAGINA_PROCESSO, RAIZ
from test_proderj_db import MICROSOFT, link, siga  # noqa: F401 (fixture `siga`)

from pncp_ti.config import get_settings, web_dsn
from pncp_ti.fontes import proderj
from pncp_ti.proderj_url import RAIZ_ARQUIVOS

CNPJ_ESTADO = "42498600000171"


async def como_web(nome_banco_teste: str, sql: str, parametros=()):
    dsn = web_dsn(replace(get_settings(), postgres_db=nome_banco_teste))
    async with await psycopg.AsyncConnection.connect(dsn) as conn:
        return await (await conn.execute(sql, parametros)).fetchall()


@pytest.fixture
async def publicado(conn_ingest, siga):  # noqa: F811
    atual = link(MICROSOFT, NODE)
    arquivos = {NODE: proderj.extrair_arquivos(PAGINA_PROCESSO, NODE)}
    await proderj.publicar(conn_ingest, {atual.processo: atual}, 1, uuid4(), arquivos)


async def test_view_traz_os_arquivos_do_processo_da_ata_em_ordem(publicado, nome_banco_teste):
    linhas = await como_web(
        nome_banco_teste,
        "SELECT id_ata, tipo, ordem FROM v_ata_proderj_arquivos ORDER BY id_ata, ordem, sequencia",
    )
    assert {r[0] for r in linhas} == {"P1"}  # P2/P3/P4 sem arquivos; S9 é de outro órgão
    assert [r[1] for r in linhas][:4] == [
        "Termo de Referência",
        "Estudo Técnico Preliminar",
        "Edital",
        "Ata de Registro de Preços",
    ]
    assert len(linhas) == 8


async def test_nova_carga_troca_os_arquivos_e_nao_deixa_resto(
    conn_ingest, publicado, nome_banco_teste
):
    novo = link(MICROSOFT, NODE)
    outra = proderj.extrair_arquivos(f'<a href="{RAIZ}EDITAL_60.pdf">x</a>', NODE)  # só um arquivo
    await proderj.publicar(conn_ingest, {novo.processo: novo}, 1, uuid4(), {NODE: outra})
    n = await (await conn_ingest.execute("SELECT count(*) AS n FROM proderj_arquivos")).fetchone()
    assert n["n"] == len(outra) == 1
    assert len(await como_web(nome_banco_teste, "SELECT 1 FROM v_ata_proderj_arquivos")) == 1


async def test_arquivo_de_node_que_nao_esta_nos_links_nao_e_gravado(conn_ingest, siga):  # noqa: F811
    atual = link(MICROSOFT, NODE)
    solto = proderj.extrair_arquivos(PAGINA_PROCESSO, 999)
    await proderj.publicar(conn_ingest, {atual.processo: atual}, 1, uuid4(), {999: solto})
    n = await (await conn_ingest.execute("SELECT count(*) AS n FROM proderj_arquivos")).fetchone()
    assert n["n"] == 0


async def test_banco_recusa_url_fora_do_site_e_web_reader_nao_le_a_tabela(
    conn_ingest, nome_banco_teste
):
    carga = uuid4()
    await conn_ingest.execute(
        "INSERT INTO cargas (id, fonte, data_referencia, status) "
        "VALUES (%s, 'proderj', current_date, 'em_andamento')",
        (carga,),
    )
    with pytest.raises(psycopg.errors.CheckViolation):
        await conn_ingest.execute(
            "INSERT INTO proderj_arquivos VALUES (%s, 1, 1, 'Edital', 2, 't', 'https://x.test/a.pdf')",
            (carga,),
        )
    await conn_ingest.rollback()
    for escapa in ("%2e%2e/%2e%2e/node/1.pdf", "a/../b.pdf", "a%2Fb.pdf", "x.pdf?y=1", "a\\b.pdf"):
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn_ingest.execute(
                "INSERT INTO proderj_arquivos VALUES (%s, 1, 1, 'Edital', 2, 't', %s)",
                (carga, RAIZ_ARQUIVOS + escapa),
            )
        await conn_ingest.rollback()
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        await como_web(nome_banco_teste, "SELECT * FROM proderj_arquivos")


@pytest.mark.parametrize(("texto", "esperado"), CASOS_CHAVE)
async def test_funcao_sql_da_chave_concorda_com_o_python(conn_ingest, texto, esperado):
    linha = await (
        await conn_ingest.execute("SELECT ata_numero_chave(%s) AS c", (texto,))
    ).fetchone()
    assert linha["c"] == esperado == proderj.chave_da_ata(texto)


def ata_pncp(carga, id_origem, numero, controle) -> web_dados.Comando:
    return (
        "INSERT INTO atas (carga_id, id_origem, numero, objeto, orgao, status_origem, is_ti, "
        "vigente_na_origem, fim, numero_controle_pncp) "
        "VALUES (%s, %s, %s, 'objeto', 'ESTADO DO RIO DE JANEIRO', 'Válida', true, true, %s, %s)",
        (carga, id_origem, numero, web_dados.FIM, controle),
    )


async def test_ata_gemea_casa_numero_e_cnpj_do_estado(conn_ingest, siga, nome_banco_teste):  # noqa: F811
    carga = uuid4()
    comandos = [
        (
            "INSERT INTO cargas (id, fonte, data_referencia, status, ativa) "
            "VALUES (%s, 'pncp_busca', %s, 'concluida', true)",
            (carga, web_dados.HOJE),
        ),
        ata_pncp(
            carga, "G1", "Ata nº 0001/2026/403200-01/2026", f"{CNPJ_ESTADO}-1-000007/2026-000001"
        ),
        ata_pncp(
            carga, "G2", "Ata nº 0001/2026/403200-01/2026", "99999999000199-1-000007/2026-000001"
        ),
        ata_pncp(
            carga, "G3", "Ata nº 0002/2026/403200-01/2026", f"{CNPJ_ESTADO}-1-000008/2026-000001"
        ),
        web_dados.REFRESH,
    ]
    for comando, parametros in comandos:
        await conn_ingest.execute(comando, parametros)
    await conn_ingest.commit()
    linhas = await como_web(
        nome_banco_teste, "SELECT id_ata, gemea_fonte, gemea_id FROM v_ata_gemea_pncp ORDER BY 1"
    )
    # P1..P4 têm o número 1/2026/403200-01; só a gêmea do CNPJ do Estado entra (G1).
    assert {tuple(r) for r in linhas} == {
        ("P1", "pncp_busca", "G1"),
        ("P2", "pncp_busca", "G1"),
        ("P3", "pncp_busca", "G1"),
        ("P4", "pncp_busca", "G1"),
    }
