"""Contrato real da API de arquivos do PNCP (R7.1). Opcional: roda só com PNCP_TI_TESTES_REDE=1.

A API não tem documentação formal para esse endpoint; este teste falha alto se os campos que a
carga lê mudarem. Não roda no CI (rede externa e instável).
"""

from __future__ import annotations

import os

import pytest

from pncp_ti.fontes import pncp_arquivos as p

pytestmark = [
    pytest.mark.rede,
    pytest.mark.skipif(
        os.environ.get("PNCP_TI_TESTES_REDE") != "1", reason="defina PNCP_TI_TESTES_REDE=1"
    ),
]

# Compra de TI com TR e ETP publicados como arquivos próprios (amostra de 28/11/2026).
COMPRA = p.Compra("00394452000103", 2026, 19022)


async def test_arquivos_reais_mantem_o_contrato_lido_pela_carga():
    async with p._cliente() as client:
        resposta = await p._consultor(client)(COMPRA)
    arquivos = p.extrair_arquivos(resposta, COMPRA)
    tipos = {a.tipo for a in arquivos}
    assert {"Termo de Referência", "Estudo Técnico Preliminar", "Edital"} <= tipos
    assert all(a.url.startswith(p.PREFIXO_URL) for a in arquivos)
