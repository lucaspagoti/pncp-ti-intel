"""Documentos da contratação (R7.1, ADR 0047): o cartão no detalhe das atas do ARP e do PNCP."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from comum import CONTRASTE_JS
from conftest import CELULAR
from pdfs import edital
from playwright.sync_api import Page, expect

from pncp_ti.config import get_settings, ingest_dsn
from pncp_ti.fontes import pncp_arquivos, pncp_tr, pncp_tr_leitor

FIXTURES = Path(__file__).parents[1] / "fixtures" / "pncp_arquivos"
COMPRAS = {
    # ata: (número de controle, compra, fixture ou None se ainda não consultada)
    "A1": ("00394452000103-1-019022/2026-000014", "00394452000103-2026-19022", "compra_com_tr_etp"),
    "A2": ("18715532000170-1-000175/2024-000001", "18715532000170-2024-175", "compra_so_edital"),
    "F1": ("01367853000129-1-000038/2025-000014", "01367853000129-2025-38", None),
}
TR = "https://pncp.gov.br/pncp-api/v1/orgaos/00394452000103/compras/2026/19022/arquivos/5"


@pytest.fixture(scope="module", autouse=True)
def documentos(base_url, nome_banco_teste):
    """Liga três atas do ARP a compras do PNCP só para este módulo; desfaz ao fim."""
    dsn = ingest_dsn(replace(get_settings(), postgres_db=nome_banco_teste))
    with psycopg.connect(dsn) as conn:
        for ata, (controle, compra, nome) in COMPRAS.items():
            conn.execute(
                "UPDATE atas SET numero_controle_pncp = %s WHERE id_origem = %s", (controle, ata)
            )
            if nome is None:
                continue
            bruto = json.loads((FIXTURES / f"{nome}.json").read_text(encoding="utf-8"))
            arquivos = pncp_arquivos.extrair_arquivos(bruto, pncp_arquivos.compra_da_chave(compra))
            conn.execute(
                "INSERT INTO pncp_compras_consultadas (compra, consultado_em, status, arquivos, "
                "ultimo_ok) VALUES (%s, now(), 'ok', %s, now())",
                (compra, len(arquivos)),
            )
            for a in arquivos:
                conn.execute(
                    "INSERT INTO pncp_arquivos VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (compra, a.sequencial, a.tipo_id, a.tipo, a.titulo, a.url, a.publicado_em),
                )
        conn.execute(
            "INSERT INTO cargas (id, fonte, data_referencia, status, ativa, concluido_em) "
            "VALUES (%s, 'pncp_arquivos', current_date, 'concluida', true, now())",
            (uuid4(),),
        )
        conn.execute("SELECT atualizar_busca()")
    yield
    with psycopg.connect(dsn) as conn:
        conn.execute("DELETE FROM pncp_compras_consultadas")
        conn.execute("DELETE FROM cargas WHERE fonte = 'pncp_arquivos'")
        conn.execute(
            "UPDATE atas SET numero_controle_pncp = NULL WHERE id_origem IN ('A1', 'A2', 'F1')"
        )
        conn.execute("SELECT atualizar_busca()")


def test_tr_fica_a_um_clique_e_abre_em_nova_aba(page: Page, base_url):
    page.goto(f"{base_url}/ata/compras_arp/A1")
    cartao = page.locator(".documentos")
    expect(cartao.get_by_role("heading", name="Documentos da contratação")).to_be_visible()
    expect(cartao.locator(".doc-tipo").first).to_have_text("Termo de Referência")
    tr = cartao.get_by_role("link", name="Termo de Referência")
    expect(tr).to_have_attribute("href", TR)
    expect(tr).to_have_attribute("target", "_blank")
    expect(tr).to_have_attribute("rel", "noopener noreferrer")
    # O cartão vem antes da tabela de itens: o TR aparece sem rolar até os preços.
    assert cartao.bounding_box()["y"] < page.locator("#itens").bounding_box()["y"]


def test_demais_documentos_abrem_pelo_teclado(page: Page, base_url):
    page.goto(f"{base_url}/ata/compras_arp/A1")
    outros = page.locator(".docs-outros")
    expect(outros.locator(".docs a").first).not_to_be_visible()
    outros.locator("summary").focus()
    page.keyboard.press("Enter")
    expect(outros.locator(".docs a")).to_have_count(4)
    expect(outros.locator(".docs a").first).to_be_visible()


def test_so_edital_explica_onde_esta_o_tr(page: Page, base_url):
    page.goto(f"{base_url}/ata/compras_arp/A2")
    expect(page.locator(".documentos .doc-tipo")).to_have_text(["Edital"] * 3)
    expect(page.locator(".documentos .nota-docs")).to_contain_text("anexo do Edital")
    assert page.evaluate(CONTRASTE_JS, ".documentos .nota-docs") >= 4.5


def test_compra_nao_consultada_leva_ao_pncp(page: Page, base_url):
    page.goto(f"{base_url}/ata/compras_arp/F1")
    expect(page.locator(".documentos .nota-docs")).to_contain_text("Ainda não consultamos")
    expect(page.get_by_role("link", name="Ver a contratação no PNCP")).to_have_attribute(
        "href", "https://pncp.gov.br/app/editais/01367853000129/2025/38"
    )


def test_cartao_cabe_no_celular_com_alvo_de_toque(page: Page, base_url):
    page.set_viewport_size(CELULAR)
    page.goto(f"{base_url}/ata/compras_arp/A1")
    assert page.evaluate("document.documentElement.scrollWidth") <= CELULAR["width"]
    for link in page.locator(".documentos .docs > li > a").all():
        if link.is_visible():
            assert link.bounding_box()["height"] >= 44


def test_sem_erro_de_console_nem_de_csp(page: Page, base_url, erros_console):
    page.goto(f"{base_url}/ata/compras_arp/A1")
    page.goto(f"{base_url}/ata/compras_arp/F1")
    assert erros_console == []


@pytest.fixture
def tr_separado(nome_banco_teste, pasta_tr):
    """A2 com o TR separado do Edital: grava o PDF e a linha em `pncp_tr`; desfaz ao fim."""
    resultado = pncp_tr_leitor.localizar(edital())
    sha = pncp_tr.gravar_arquivo(pasta_tr, resultado.conteudo, "pdf")
    dsn = ingest_dsn(replace(get_settings(), postgres_db=nome_banco_teste))
    with psycopg.connect(dsn) as conn:
        conn.execute(
            "INSERT INTO pncp_tr (compra, edital_assinatura, doc_sequencial, situacao, origem, "
            "fim_por, formato, pagina_inicial, pagina_final, total_paginas, sha256, bytes, "
            "versao) VALUES ('18715532000170-2024-175', 'x', 1, 'ok', 'paginas_do_pdf', 'anexo', "
            "'pdf', 6, 9, 12, %s, %s, %s)",
            (sha, len(resultado.conteudo), pncp_tr_leitor.VERSAO),
        )
    yield resultado.conteudo
    with psycopg.connect(dsn) as conn:
        conn.execute("DELETE FROM pncp_tr")


def test_tr_separado_aparece_primeiro_e_o_clique_entrega_o_pdf(page: Page, base_url, tr_separado):
    page.goto(f"{base_url}/ata/compras_arp/A2")
    cartao = page.locator(".documentos")
    expect(cartao.locator(".doc-tipo").first).to_have_text("Termo de Referência")
    expect(cartao.locator(".doc-titulo").first).to_have_text(
        "Separado do Edital · páginas 6 a 9 de 12"
    )
    tr = cartao.get_by_role("link", name="Termo de Referência")
    expect(tr).to_have_attribute("href", "/ata/compras_arp/A2/tr")
    expect(tr).to_have_attribute("target", "_blank")
    expect(cartao.locator(".nota-docs")).to_contain_text("separado do Edital automaticamente")
    assert page.evaluate(CONTRASTE_JS, ".documentos .nota-docs") >= 4.5

    resposta = page.request.get(f"{base_url}/ata/compras_arp/A2/tr")
    assert resposta.status == 200 and resposta.headers["content-type"] == "application/pdf"
    assert resposta.body() == tr_separado and resposta.body()[:5] == b"%PDF-"


def test_tr_separado_cabe_no_celular_sem_erro_de_console(
    page: Page, base_url, tr_separado, erros_console
):
    page.set_viewport_size(CELULAR)
    page.goto(f"{base_url}/ata/compras_arp/A2")
    assert page.evaluate("document.documentElement.scrollWidth") <= CELULAR["width"]
    primeiro = page.locator(".documentos .docs > li > a").first
    assert primeiro.bounding_box()["height"] >= 44
    assert erros_console == []
