"""O TR separado do Edital na página da ata e o arquivo servido (R7.2, ADR 0048)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace

import httpx
import pytest
from pdfs import edital
from test_web import dados  # noqa: F401 (fixture)
from test_web_documentos import bloco, documentos  # noqa: F401 (fixture `documentos`)

from pncp_ti.config import get_settings, web_dsn
from pncp_ti.fontes import pncp_tr as t
from pncp_ti.fontes import pncp_tr_leitor as leitor
from pncp_ti.web.app import criar_app

SO_EDITAL = "18715532000170-2024-175"
COMPLETA = "00394452000103-2026-19022"


@pytest.fixture
async def cliente_tr(nome_banco_teste, dados, tmp_path):  # noqa: F811
    dsn = web_dsn(replace(get_settings(), postgres_db=nome_banco_teste))
    app = criar_app(dsn, tr_dir=tmp_path)
    async with app.router.lifespan_context(app):
        transporte = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transporte, base_url="http://testserver") as c:
            yield c


@pytest.fixture
async def tr_separado(conn_ingest, documentos, tmp_path):  # noqa: F811
    """A2 (compra só com Edital) com o TR já separado e gravado em disco."""
    resultado = leitor.localizar(edital())
    assert resultado.situacao == "ok"
    sha = hashlib.sha256(resultado.conteudo).hexdigest()
    t.gravar_arquivo(tmp_path, resultado.conteudo, "pdf")
    await conn_ingest.execute(
        "INSERT INTO pncp_tr (compra, edital_assinatura, doc_sequencial, situacao, origem, "
        "fim_por, formato, pagina_inicial, pagina_final, total_paginas, sha256, bytes, versao) "
        "VALUES (%s, 'x', 1, 'ok', 'paginas_do_pdf', 'anexo', 'pdf', 6, 9, 12, %s, %s, %s)",
        (SO_EDITAL, sha, len(resultado.conteudo), leitor.VERSAO),
    )
    await conn_ingest.commit()
    return resultado.conteudo


async def test_cartao_mostra_o_tr_separado_primeiro_e_some_a_nota_de_ausencia(
    cliente_tr, tr_separado
):
    html = bloco((await cliente_tr.get("/ata/compras_arp/A2")).text)
    tipos = re.findall(r'<span class="doc-tipo">([^<]+)</span>', html)
    assert tipos[:2] == ["Termo de Referência", "Edital"]
    assert "Separado do Edital · páginas 6 a 9 de 12" in html
    assert 'href="/ata/compras_arp/A2/tr"' in html and 'rel="noopener noreferrer"' in html
    assert "foi separado do Edital automaticamente" in html
    assert "costuma vir como anexo do Edital" not in html


async def test_serve_o_pdf_so_com_o_tr(cliente_tr, tr_separado):
    r = await cliente_tr.get("/ata/compras_arp/A2/tr")
    assert r.status_code == 200 and r.content == tr_separado
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("inline;")
    assert SO_EDITAL in r.headers["content-disposition"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"


async def test_ata_sem_tr_separado_responde_404(cliente_tr, documentos):  # noqa: F811
    assert (await cliente_tr.get("/ata/compras_arp/A2/tr")).status_code == 404
    assert (await cliente_tr.get("/ata/compras_arp/A1/tr")).status_code == 404  # TR do órgão
    assert (await cliente_tr.get("/ata/siga_rj/S1/tr")).status_code == 404
    assert (await cliente_tr.get("/ata/compras_arp/NAO-EXISTE/tr")).status_code == 404
    assert (await cliente_tr.get("/ata/inventada/A2/tr")).status_code == 404


async def test_arquivo_ausente_no_disco_responde_404(cliente_tr, tr_separado, tmp_path):
    for arquivo in tmp_path.glob("*.pdf"):
        arquivo.unlink()
    assert (await cliente_tr.get("/ata/compras_arp/A2/tr")).status_code == 404
    html = bloco((await cliente_tr.get("/ata/compras_arp/A2")).text)
    assert "Termo de Referência" in html  # a página continua, o clique é que dá 404


async def test_hash_forjado_no_banco_nao_sai_da_pasta(
    cliente_tr, conn_ingest, tr_separado, tmp_path
):
    """Defesa em profundidade: o CHECK do banco já recusa, a rota também não monta o caminho."""
    import psycopg

    with pytest.raises(psycopg.errors.CheckViolation):
        await conn_ingest.execute("UPDATE pncp_tr SET sha256 = '../../etc/passwd'")


async def test_tr_proprio_do_orgao_tem_precedencia(cliente_tr, conn_ingest, tr_separado):
    await conn_ingest.execute(
        "INSERT INTO pncp_arquivos (compra, sequencial, tipo, titulo, url) VALUES "
        "(%s, 9, 'Termo de Referência', 'TR do órgão', 'https://pncp.gov.br/pncp-api/v1/x/9')",
        (SO_EDITAL,),
    )
    await conn_ingest.commit()
    html = bloco((await cliente_tr.get("/ata/compras_arp/A2")).text)
    assert "Separado do Edital" not in html and "TR do órgão" in html
    assert (await cliente_tr.get("/ata/compras_arp/A2/tr")).status_code == 404


async def test_pacote_do_edital_e_docx_tem_texto_proprio(cliente_tr, conn_ingest, documentos):  # noqa: F811
    await conn_ingest.execute(
        "INSERT INTO pncp_tr (compra, edital_assinatura, doc_sequencial, situacao, origem, "
        "fim_por, formato, pagina_inicial, pagina_final, total_paginas, sha256, bytes, versao) "
        "VALUES (%s, 'x', 1, 'ok', 'membro_zip', 'arquivo_inteiro', 'pdf', 1, 16, 16, %s, 10, 1)",
        (SO_EDITAL, "b" * 64),
    )
    await conn_ingest.commit()
    html = bloco((await cliente_tr.get("/ata/compras_arp/A2")).text)
    assert "Separado do pacote do Edital · 16 páginas" in html
