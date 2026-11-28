"""Bloco "Documentos da contratação" no detalhe da ata (R7.1, ADR 0047)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from test_web import cliente, dados  # noqa: F401 (fixtures)

from pncp_ti.fontes import pncp_arquivos as p

FIXTURES = Path(__file__).parent / "fixtures" / "pncp_arquivos"
COMPLETA = "00394452000103-1-019022/2026-000014"
SO_EDITAL = "18715532000170-1-000175/2024-000001"


def fixture(nome: str):
    return json.loads((FIXTURES / nome).read_text(encoding="utf-8"))


async def ligar(conn_ingest, id_ata: str, controle: str) -> None:
    await conn_ingest.execute(
        "UPDATE atas SET numero_controle_pncp = %s WHERE id_origem = %s", (controle, id_ata)
    )
    await conn_ingest.execute("SELECT atualizar_busca()")
    await conn_ingest.commit()


async def consultar_com(respostas: dict[str, object]):
    async def consultar(compra: p.Compra):
        return respostas[compra.chave]

    return consultar


@pytest.fixture
async def documentos(conn_ingest, dados):  # noqa: F811
    """A1 com TR, ETP e Edital próprios; A2 só com Edital e retificações."""
    await ligar(conn_ingest, "A1", COMPLETA)
    await ligar(conn_ingest, "A2", SO_EDITAL)
    respostas = {
        "00394452000103-2026-19022": fixture("compra_com_tr_etp.json"),
        "18715532000170-2024-175": fixture("compra_so_edital.json"),
    }
    await p.carregar(conn_ingest, await consultar_com(respostas), minutos=10)


def bloco(html: str) -> str:
    achado = re.search(r'<section class="cartao documentos".*?</section>', html, re.S)
    return achado.group(0) if achado else ""


async def test_tr_e_etp_aparecem_primeiro_e_os_demais_recolhidos(cliente, documentos):  # noqa: F811
    r = await cliente.get("/ata/compras_arp/A1")
    html = bloco(r.text)
    assert r.status_code == 200 and html
    tipos = re.findall(r'<span class="doc-tipo">([^<]+)</span>', html)
    assert tipos[:3] == ["Termo de Referência", "Estudo Técnico Preliminar", "Edital"]
    assert "Ver mais 4 documentos" in html
    assert "7 documentos" in html
    assert (
        'href="https://pncp.gov.br/pncp-api/v1/orgaos/00394452000103/compras/2026/19022/arquivos/5"'
        in html
    )
    assert 'href="https://pncp.gov.br/app/editais/00394452000103/2026/19022"' in html
    assert 'rel="noopener noreferrer"' in html
    assert "não publicou o Termo de Referência" not in html


async def test_so_edital_avisa_que_o_tr_costuma_vir_anexo(cliente, documentos):  # noqa: F811
    html = bloco((await cliente.get("/ata/compras_arp/A2")).text)
    assert re.findall(r'<span class="doc-tipo">([^<]+)</span>', html) == ["Edital"] * 3
    assert "Retificação de 05/12/2024" in html and "Ver mais" not in html
    assert "costuma vir como anexo do Edital" in html


async def test_compra_ainda_nao_consultada(cliente, conn_ingest):  # noqa: F811
    await ligar(conn_ingest, "A1", COMPLETA)
    html = bloco((await cliente.get("/ata/compras_arp/A1")).text)
    assert "Ainda não consultamos" in html and "doc-tipo" not in html
    assert 'href="https://pncp.gov.br/app/editais/00394452000103/2026/19022"' in html


async def test_ata_do_siga_nao_tem_o_bloco(cliente, documentos):  # noqa: F811
    r = await cliente.get("/ata/siga_rj/S1")
    assert r.status_code == 200 and "Documentos da contratação" not in r.text


async def test_titulo_de_terceiros_e_escapado(cliente, conn_ingest, documentos):  # noqa: F811
    await conn_ingest.execute(
        "UPDATE pncp_arquivos SET titulo = '<script>alert(1)</script>' WHERE sequencial = 5"
    )
    await conn_ingest.commit()
    html = bloco((await cliente.get("/ata/compras_arp/A1")).text)
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html


async def test_sem_tr_nem_edital_tem_nota_propria(cliente, conn_ingest, documentos):  # noqa: F811
    await conn_ingest.execute(
        "DELETE FROM pncp_arquivos WHERE compra = '18715532000170-2024-175' AND sequencial > 1"
    )
    await conn_ingest.execute(
        "UPDATE pncp_arquivos SET tipo = 'Aviso de Contratação Direta' "
        "WHERE compra = '18715532000170-2024-175'"
    )
    await conn_ingest.commit()
    html = bloco((await cliente.get("/ata/compras_arp/A2")).text)
    assert re.findall(r'<span class="doc-tipo">([^<]+)</span>', html) == [
        "Aviso de Contratação Direta"
    ]
    assert "nem Edital no PNCP" in html and "anexo do Edital" not in html


async def test_lista_cortada_mostra_o_total_e_avisa(cliente, conn_ingest, documentos):  # noqa: F811
    await conn_ingest.execute(
        "UPDATE pncp_compras_consultadas SET arquivos = 250 "
        "WHERE compra = '18715532000170-2024-175'"
    )
    await conn_ingest.commit()
    html = bloco((await cliente.get("/ata/compras_arp/A2")).text)
    assert "250 documentos" in html
    assert "Mostramos 3 de 250 documentos" in html


async def test_projeto_basico_ocupa_o_lugar_do_tr(cliente, conn_ingest, documentos):  # noqa: F811
    """QA-R7-001: Projeto Básico faz o papel do TR; vem primeiro e não aciona a nota de ausência."""
    await conn_ingest.execute(
        "UPDATE pncp_arquivos SET tipo = 'Projeto Básico' "
        "WHERE compra = '18715532000170-2024-175' AND sequencial = 3"
    )
    await conn_ingest.commit()
    html = bloco((await cliente.get("/ata/compras_arp/A2")).text)
    assert re.findall(r'<span class="doc-tipo">([^<]+)</span>', html)[0] == "Projeto Básico"
    assert "anexo do Edital" not in html and "nem Edital" not in html
