"""Documentos da contratação no PNCP (R7.1, ADR 0047): parse, chave da compra e coleta."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from compras_mcp.errors import (
    ComprasError,
    ComprasNotFoundError,
    ComprasServerError,
    ComprasTimeoutError,
)

from pncp_ti.fontes import pncp_arquivos as p
from pncp_ti.fontes.siga_csv import ErroValidacao

FIXTURES = Path(__file__).parent / "fixtures" / "pncp_arquivos"
COMPLETA = p.Compra("00394452000103", 2026, 19022)
SO_EDITAL = p.Compra("18715532000170", 2024, 175)

# (número de controle, chave esperada); a função SQL `pncp_compra()` (0013) segue a mesma tabela.
CASOS_CONTROLE = [
    ("18715532000170-1-000175/2024-000001", "18715532000170-2024-175"),
    ("00394452000103-1-019022/2026-000014", "00394452000103-2026-19022"),
    (" 01367853000129-1-000038/2025-000014 ", "01367853000129-2025-38"),
    ("18715532000170-1-000000/2024-000001", None),  # sequencial zero
    ("18715532000170-2-000175/2024-000001", None),  # tipo 2 é contrato, não compra
    ("18715532000170-1-000175/2024", None),  # sem o sequencial da ata
    ("1871553200017-1-000175/2024-000001", None),  # CNPJ curto
    ("", None),
    (None, None),
]


def fixture(nome: str):
    return json.loads((FIXTURES / nome).read_text(encoding="utf-8"))


@pytest.mark.parametrize(("controle", "esperado"), CASOS_CONTROLE)
def test_compra_do_controle(controle, esperado):
    compra = p.compra_do_controle(controle)
    assert (compra.chave if compra else None) == esperado


def test_chave_e_caminho_da_compra_vao_e_voltam():
    assert p.compra_da_chave(SO_EDITAL.chave) == SO_EDITAL
    assert SO_EDITAL.caminho == "/v1/orgaos/18715532000170/compras/2024/175/arquivos"


def test_extrai_tr_etp_e_demais_da_resposta_real():
    arquivos = p.extrair_arquivos(fixture("compra_com_tr_etp.json"), COMPLETA)
    assert [a.sequencial for a in arquivos] == [1, 2, 3, 4, 5, 6, 7]
    tipos = {a.tipo for a in arquivos}
    assert {"Termo de Referência", "Estudo Técnico Preliminar", "Edital"} <= tipos
    tr = next(a for a in arquivos if a.tipo == "Termo de Referência")
    assert tr.url == (
        "https://pncp.gov.br/pncp-api/v1/orgaos/00394452000103/compras/2026/19022/arquivos/5"
    )
    assert tr.tipo_id == 4 and tr.publicado_em is not None


def test_compra_so_com_edital_e_retificacoes():
    arquivos = p.extrair_arquivos(fixture("compra_so_edital.json"), SO_EDITAL)
    assert [a.tipo for a in arquivos] == ["Edital"] * 3
    assert arquivos[1].titulo == "Retificação de 05/12/2024"


def test_documento_inativo_fica_de_fora():
    bruto = fixture("compra_so_edital.json")
    bruto[0]["statusAtivo"] = False
    assert [a.sequencial for a in p.extrair_arquivos(bruto, SO_EDITAL)] == [2, 3]


def test_titulo_longo_e_espacos_sao_normalizados():
    bruto = fixture("compra_so_edital.json")[:1]
    bruto[0]["titulo"] = "  Edital \n  " + "x" * 500
    (arquivo,) = p.extrair_arquivos(bruto, SO_EDITAL)
    assert arquivo.titulo.startswith("Edital x") and len(arquivo.titulo) == p.LIMITE_TITULO


@pytest.mark.parametrize(
    "estrago",
    [
        lambda d: {"data": d},  # envelope em vez de lista
        lambda d: ["texto"],
        lambda d: [{**d[0], "url": None}],
        lambda d: [{**d[0], "tipoDocumentoNome": None}],
        lambda d: [{**d[0], "sequencialDocumento": "1"}],
        lambda d: [{**d[0], "url": "https://outro.site/arquivo.pdf"}],
    ],
)
def test_formato_inesperado_e_erro_de_contrato(estrago):
    with pytest.raises(ErroValidacao) as erro:
        p.extrair_arquivos(estrago(fixture("compra_so_edital.json")), SO_EDITAL)
    assert erro.value.tipo == "contrato"


class Relogio:
    def __init__(self, passo: float = 1.0) -> None:
        self.agora, self.passo = 0.0, passo

    def __call__(self) -> float:
        self.agora += self.passo
        return self.agora


def consultor(respostas: dict[str, object]):
    chamadas: list[str] = []

    async def consultar(compra: p.Compra):
        chamadas.append(compra.chave)
        resposta = respostas[compra.chave]
        if isinstance(resposta, Exception):
            raise resposta
        return resposta

    return consultar, chamadas


async def test_coleta_le_a_fila_e_trata_404_como_sem_documento():
    consultar, _ = consultor(
        {SO_EDITAL.chave: fixture("compra_so_edital.json"), COMPLETA.chave: ComprasNotFoundError()}
    )
    fila = [SO_EDITAL.chave, COMPLETA.chave]
    coleta = await p.coletar(consultar, fila, fila, minutos=10, pausa=0)
    assert len(coleta.lidas[SO_EDITAL.chave]) == 3
    assert coleta.lidas[COMPLETA.chave] == [] and coleta.falhas == {}


async def test_coleta_para_quando_acaba_o_orcamento():
    fila = [f"18715532000170-2024-{n}" for n in range(1, 11)]
    consultar, chamadas = consultor(dict.fromkeys(fila, []))
    # Cada leitura do relógio avança 60 s; orçamento de 3 min.
    coleta = await p.coletar(consultar, fila, fila, minutos=3, pausa=0, relogio=Relogio(60))
    assert 0 < len(chamadas) < len(fila)
    assert coleta.pendentes == 10 and len(coleta.lidas) == len(chamadas)


async def test_falha_isolada_fica_para_a_proxima():
    fila = [f"18715532000170-2024-{n}" for n in range(1, 6)]
    respostas = dict.fromkeys(fila, [])
    respostas[fila[2]] = ComprasTimeoutError("lento")
    consultar, _ = consultor(respostas)
    coleta = await p.coletar(consultar, fila, fila, minutos=10, pausa=0)
    assert list(coleta.falhas) == [fila[2]] and len(coleta.lidas) == 4
    assert coleta.falhas[fila[2]].startswith("ComprasTimeoutError")


async def test_maioria_de_falhas_nao_publica():
    fila = [f"18715532000170-2024-{n}" for n in range(1, 6)]
    respostas: dict[str, object] = dict.fromkeys(fila, ComprasServerError("503"))
    respostas[fila[0]] = respostas[fila[2]] = []
    consultar, _ = consultor(respostas)
    with pytest.raises(ErroValidacao) as erro:
        await p.coletar(consultar, fila, fila, minutos=10, pausa=0)
    assert erro.value.tipo == "rede"


async def test_api_fora_do_ar_para_cedo():
    fila = [f"18715532000170-2024-{n}" for n in range(1, 100)]
    consultar, chamadas = consultor(dict.fromkeys(fila, ComprasServerError("503")))
    with pytest.raises(ErroValidacao) as erro:
        await p.coletar(consultar, fila, fila, minutos=10, pausa=0)
    assert erro.value.tipo == "rede" and len(chamadas) == p.MAX_FALHAS_SEGUIDAS


async def test_contrato_quebrado_interrompe_a_coleta():
    fila = [SO_EDITAL.chave]
    consultar, _ = consultor({SO_EDITAL.chave: {"inesperado": True}})
    with pytest.raises(ErroValidacao) as erro:
        await p.coletar(consultar, fila, fila, minutos=10, pausa=0)
    assert erro.value.tipo == "contrato"


def test_medicao_separa_tr_proprio_de_so_edital():
    from pncp_ti.fontes import pncp_arquivos_auditoria as m

    def linha(atas, consultada=True, tr=False, edital=False, documentos=0, etp=False, zip_=False):
        return {
            "atas": atas,
            "consultada": consultada,
            "tem_tr": tr,
            "tem_etp": etp,
            "tem_edital": edital,
            "edital_zip": zip_,
            "documentos": documentos,
        }

    linhas = [
        linha(3, tr=True, edital=True, etp=True, documentos=7),
        linha(1, edital=True, documentos=3, zip_=True),
        linha(1, edital=True, documentos=1),
        linha(1, documentos=0),
        linha(2, consultada=False),
    ]
    assert [m.grupo(x) for x in linhas] == ["tr", "so_edital", "so_edital", "vazia", "pendente"]
    texto = m.relatorio(linhas, [{"tipo": "Edital", "compras": 3}], "28/11/2026")
    assert "| TR como arquivo próprio | 1 | 20,0% | 3 | 37,5% |" in texto
    assert "têm um Edital cujo título termina em `.zip`" in texto and "1 (50,0%)" in texto


async def test_compra_sem_documento_responde_204_e_vira_lista_vazia():
    import httpx

    chamadas = []

    def responder(pedido: httpx.Request) -> httpx.Response:
        chamadas.append(pedido.url.path)
        if pedido.url.path.endswith("/175/arquivos"):
            return httpx.Response(204, headers={"content-type": "application/json"})
        return httpx.Response(200, text="<html>manutenção</html>")

    async with p._cliente() as client:
        await client._client.aclose()
        client._client = httpx.AsyncClient(
            base_url=p.URL_API, transport=httpx.MockTransport(responder)
        )
        consultar = p._consultor(client)
        assert await consultar(SO_EDITAL) == []
        with pytest.raises(ComprasError):  # outra resposta não JSON continua sendo falha
            await consultar(COMPLETA)
    assert len(chamadas) == 4
