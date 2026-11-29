"""E2E da web (W0, ADR 0029): Chromium do Playwright contra um uvicorn real no banco de teste.

Só rodam com `PNCP_TI_E2E=1` (`make e2e`); no `make test` ficam como pulados.
"""

from __future__ import annotations

import os
import socket
import threading
import time
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
import uvicorn
import web_dados

from pncp_ti.config import get_settings, ingest_dsn, web_dsn
from pncp_ti.web.app import criar_app

ATAS_PAGINACAO = 30  # mais que TAMANHO_PAGINA (20)
DESKTOP = {"width": 1366, "height": 768}
CELULAR = {"width": 390, "height": 844}


def pytest_collection_modifyitems(config, items):
    if os.environ.get("PNCP_TI_E2E") == "1":
        return
    pular = pytest.mark.skip(reason="E2E só com PNCP_TI_E2E=1 (make e2e)")
    for item in items:
        if "tests/e2e/" in item.nodeid:
            item.add_marker(pular)


def _semear(dsn: str) -> None:
    arp = uuid4()
    comandos = web_dados.comandos(arp=arp)
    comandos.append(
        web_dados.ata(arp, "F1", web_dados.OBJETO_FORMULA, fim=web_dados.HOJE + timedelta(days=200))
    )
    comandos += [
        web_dados.ata(arp, f"P{n:02}", f"Cabo de rede lote {n:02}") for n in range(ATAS_PAGINACAO)
    ]
    # QA-001: objeto e órgão sem espaço, que não podem alargar a página.
    longo = "zzzlongo " + "X" * 250
    comandos.append(web_dados.ata(arp, "LONGO", longo, orgao="O" * 200))
    # QA-002 (W5): item com 100 letras sem espaço, que aparece na linha "Item" do cartão.
    comandos += [
        web_dados.ata(arp, "LONGOITEM", "Aquisição de materiais diversos"),
        web_dados.item(arp, "LONGOITEM", 1, "K" * 100, 1.5),
    ]
    # Nº de item com zeros à esquerda e descrição longa, como no ARP real: o número não quebra.
    descricao = "Locação de multifuncional laser monocromática com manutenção e suprimentos " * 3
    comandos += [web_dados.item(arp, "LONGO", f"{n:05}", descricao, 0.17) for n in (1, 2)]
    # R2-001: descrição sem espaço não pode tirar o preço da folha impressa.
    comandos.append(web_dados.item(arp, "LONGO", "00003", "Y" * 250, 9.99))
    with psycopg.connect(dsn) as conn:
        conn.execute("DELETE FROM cargas")
        for comando, parametros in comandos:
            conn.execute(comando, parametros)
        conn.execute("SELECT atualizar_busca()")


def _porta_livre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def pasta_tr(tmp_path_factory):
    """Pasta dos PDFs de TR separados que o servidor do E2E serve (R7.2)."""
    return tmp_path_factory.mktemp("tr")


@pytest.fixture(scope="session")
def base_url(nome_banco_teste, pasta_tr):
    """URL de um uvicorn em thread, servindo a web com o papel `web_reader`."""
    if os.environ.get("PNCP_TI_E2E") != "1":
        pytest.skip("E2E só com PNCP_TI_E2E=1")
    configuracao = replace(get_settings(), postgres_db=nome_banco_teste)
    _semear(ingest_dsn(configuracao))
    porta = _porta_livre()
    servidor = uvicorn.Server(
        uvicorn.Config(
            criar_app(web_dsn(configuracao), tr_dir=pasta_tr),
            host="127.0.0.1",
            port=porta,
            log_level="warning",
        )
    )
    thread = threading.Thread(target=servidor.run, daemon=True)
    thread.start()
    for _ in range(100):
        if servidor.started:
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("uvicorn do E2E não subiu")
    yield f"http://127.0.0.1:{porta}"
    servidor.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    """Desktop de referência da W2 (1366); os testes de celular trocam para 390."""
    return {**browser_context_args, "viewport": DESKTOP}


@pytest.fixture
def erros_console(page):
    """Erros de console e de página (inclui violação de CSP) durante o teste."""
    erros: list[str] = []
    page.on("console", lambda m: erros.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: erros.append(str(e)))
    return erros
