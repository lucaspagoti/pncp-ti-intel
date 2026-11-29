"""Coleta do TR separado: ritmo dos downloads, paralelismo e falhas (R7.2), sem banco nem rede."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from pncp_ti.fontes import pncp_tr as t
from pncp_ti.fontes.pncp_tr_leitor import Resultado
from pncp_ti.fontes.siga_csv import ErroValidacao


def fila(n: int) -> list[t.Pendente]:
    edital = t.Edital(1, f"https://pncp.gov.br/pncp-api/v1/x/{n}", None)
    return [t.Pendente(f"{i:014}-2026-{i + 1}", "a", [edital]) for i in range(n)]


async def test_downloads_saem_espacados_e_a_leitura_corre_em_paralelo():
    inicios: list[float] = []
    simultaneas = maximo = 0

    async def baixar(url: str) -> bytes:
        inicios.append(time.monotonic())
        return b"x"

    async def ler(dados: bytes) -> Resultado:
        nonlocal simultaneas, maximo
        simultaneas += 1
        maximo = max(maximo, simultaneas)
        await asyncio.sleep(0.05)
        simultaneas -= 1
        return Resultado("nao_localizado", "sem TR")

    coleta = await t.coletar(fila(6), baixar, ler, None, minutos=1, pausa=0.03, concorrencia=2)
    assert len(coleta.avaliadas) == 6
    assert maximo == 2  # nunca passa da concorrência
    intervalos = [b - a for a, b in zip(inicios, inicios[1:], strict=False)]
    assert min(intervalos) >= 0.025  # um download por vez, com pausa entre eles


async def test_vinte_falhas_seguidas_param_a_coleta():
    chamadas = 0

    async def baixar(url: str) -> bytes:
        nonlocal chamadas
        chamadas += 1
        raise httpx.ConnectError("fora")

    async def ler(dados: bytes) -> Resultado:  # pragma: no cover - nunca chega aqui
        raise AssertionError

    with pytest.raises(ErroValidacao) as erro:
        await t.coletar(fila(100), baixar, ler, None, minutos=1, pausa=0, concorrencia=2)
    assert erro.value.tipo == "rede" and chamadas < 30  # parou cedo, sem gastar o orçamento


async def test_mais_da_metade_das_falhas_nao_publica():
    async def baixar(url: str) -> bytes:
        if url.endswith(("/0", "/1", "/2")):
            return b"x"
        raise httpx.ReadTimeout("lento")

    async def ler(dados: bytes) -> Resultado:
        return Resultado("nao_localizado")

    with pytest.raises(ErroValidacao, match="falharam"):
        await t.coletar(fila(8), baixar, ler, None, minutos=1, pausa=0, concorrencia=1)


def test_assinatura_muda_com_retificacao_e_ignora_a_ordem():
    from datetime import datetime

    a = t.assinatura_dos_editais([(1, datetime(2026, 1, 1)), (2, None)])
    assert a == t.assinatura_dos_editais([(2, None), (1, datetime(2026, 1, 1))])
    assert a != t.assinatura_dos_editais([(1, datetime(2026, 1, 2)), (2, None)])
    assert a != t.assinatura_dos_editais([(1, datetime(2026, 1, 1))])


def test_candidatos_original_primeiro_depois_o_mais_recente_e_no_maximo_dois():
    from datetime import datetime

    editais = [t.Edital(n, f"u{n}", datetime(2026, 1, n)) for n in (1, 2, 3, 4, 5)]
    ordem = [e.sequencial for e in t.ordenar_candidatos(editais)]
    assert ordem == [1, 5]
