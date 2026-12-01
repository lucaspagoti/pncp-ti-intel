"""Documentos do PRODERJ na página da ata do SIGA (R7.3, ADR 0049)."""

import re
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
import web_dados
from test_proderj_arquivos_db import CNPJ_ESTADO, ata_pncp, publicado  # noqa: F401 (fixture)
from test_proderj_db import siga  # noqa: F401 (fixture)
from test_web_documentos import bloco

from pncp_ti.config import get_settings, web_dsn
from pncp_ti.web.app import _url_proderj_arquivo, criar_app


@pytest.fixture
async def cliente(nome_banco_teste, publicado):  # noqa: F811
    dsn = web_dsn(replace(get_settings(), postgres_db=nome_banco_teste))
    app = criar_app(dsn)
    async with app.router.lifespan_context(app):
        transporte = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transporte, base_url="http://testserver") as c:
            yield c


async def test_cartao_lista_tr_etp_edital_e_ata_primeiro_e_os_demais_recolhidos(cliente):
    html = bloco((await cliente.get("/ata/siga_rj/P1")).text)
    tipos = re.findall(r'<span class="doc-tipo">([^<]+)</span>', html)
    assert tipos[:4] == [
        "Termo de Referência",
        "Estudo Técnico Preliminar",
        "Edital",
        "Ata de Registro de Preços",
    ]
    assert "8 documentos" in html and "Ver mais 4 documentos" in html
    links = re.findall(r'<li><a href="([^"]+)" target="_blank" rel="noopener noreferrer"', html)
    assert len(links) == 8
    assert all(u.startswith("https://www.rj.gov.br/proderj/sites/default/files/") for u in links)
    assert "publicados pelo PRODERJ no site dele" in html.lower() or "Documentos publicados" in html
    assert "Mesma ata no PNCP" not in html  # sem gêmea na base


async def test_ata_do_proderj_sem_documentos_nem_gemea_nao_mostra_o_cartao(cliente):
    pagina = (await cliente.get("/ata/siga_rj/P2")).text
    assert 'id="documentos"' not in pagina


async def test_ata_gemea_no_pncp_vira_link_para_a_pagina_dela(cliente, conn_ingest):
    carga = uuid4()
    for comando, parametros in [
        (
            "INSERT INTO cargas (id, fonte, data_referencia, status, ativa) "
            "VALUES (%s, 'pncp_busca', %s, 'concluida', true)",
            (carga, web_dados.HOJE),
        ),
        ata_pncp(
            carga, "G1", "Ata nº 0001/2026/403200-01/2026", f"{CNPJ_ESTADO}-1-000007/2026-000001"
        ),
        web_dados.REFRESH,
    ]:
        await conn_ingest.execute(comando, parametros)
    await conn_ingest.commit()
    html = bloco((await cliente.get("/ata/siga_rj/P2")).text)  # sem documentos, só a gêmea
    assert 'href="/ata/pncp_busca/G1"' in html and "O PRODERJ não listou documentos" in html
    com_docs = bloco((await cliente.get("/ata/siga_rj/P1")).text)
    assert 'href="/ata/pncp_busca/G1"' in com_docs


def test_filtro_so_aceita_arquivos_do_site_do_proderj():
    ok = "https://www.rj.gov.br/proderj/sites/default/files/arquivos-andamento/EDITAL.pdf"
    assert _url_proderj_arquivo(ok) == ok
    for ruim in (
        None,
        "",
        "javascript:alert(1)",
        "https://www.rj.gov.br/proderj/node/1",
        "https://evil.example/proderj/sites/default/files/x.pdf",
        "http://www.rj.gov.br/proderj/sites/default/files/x.pdf",
        "https://www.rj.gov.br/proderj/sites/default/files/%2e%2e/%2e%2e/node/1.pdf",
        "https://www.rj.gov.br/proderj/sites/default/files/../node/1.pdf",
    ):
        assert _url_proderj_arquivo(ruim) == ""
