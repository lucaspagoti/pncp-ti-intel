"""Documentos das atas do SIGA no site do PRODERJ (R7.3, ADR 0049): parse, tipo e chave da ata."""

import httpx
import pytest
from proderj_dados import CASOS_CHAVE, NODE, PAGINA_PROCESSO, RAIZ

from pncp_ti.fontes import proderj
from pncp_ti.fontes.siga_csv import ErroValidacao
from pncp_ti.proderj_url import RAIZ_ARQUIVOS, url_de_arquivo_valida


def test_extrai_so_arquivos_do_site_sem_repetir_nem_seguir_travessia():
    arquivos = proderj.extrair_arquivos(PAGINA_PROCESSO, NODE)
    nomes = [a.titulo for a in arquivos]
    assert nomes == [
        "TERMO DE REFERENCIA_ANEXO I E ANEXOS DO TR_25",
        "ESTUDO TECNICO PRELIMINAR_ANEXO II E ANEXOS DO ETP_11",
        "EDITAL_59",
        "Ata de Registro de Precos assinada",
        "Orcamento Estimado_AnexoV_Lote I_9",
        "MINUTA DA ATA DE REGISTRO DE PRECOS_ANEXO VII_12",
        "Tela SIGA Edital_32",
        "Modelo de Proposta_AnexoIII_17",
    ]
    assert all(a.url.startswith(RAIZ_ARQUIVOS) for a in arquivos)
    assert [a.sequencia for a in arquivos] == list(range(1, 9))
    assert arquivos[3].url == RAIZ + "Ata%20de%20Registro%20de%20Precos%20assinada.pdf"


def test_tipos_e_ordem_do_cartao():
    tipos = {a.titulo[:12]: (a.tipo, a.ordem) for a in proderj.extrair_arquivos(PAGINA_PROCESSO, 1)}
    assert tipos["TERMO DE REF"] == ("Termo de Referência", 0)
    assert tipos["ESTUDO TECNI"] == ("Estudo Técnico Preliminar", 1)
    assert tipos["EDITAL_59"] == ("Edital", 2)
    assert tipos["Ata de Regis"] == ("Ata de Registro de Preços", 3)
    # Minuta, tela do SIGA e modelo não fazem o papel do documento principal.
    assert tipos["MINUTA DA AT"] == ("Documento", 4)
    assert tipos["Tela SIGA Ed"] == ("Documento", 4)
    assert tipos["Orcamento Es"] == ("Documento", 4)


@pytest.mark.parametrize(
    ("nome", "esperado"),
    [
        ("Termo de Referência.pdf", ("Termo de Referência", 0)),
        ("ANEXO I - TR.pdf", ("Termo de Referência", 0)),
        ("Estudo Técnico Preliminar.pdf", ("Estudo Técnico Preliminar", 1)),
        ("ANEXO II_ETP_3.pdf", ("Estudo Técnico Preliminar", 1)),
        ("EDITAL RETIFICADO.pdf", ("Edital", 2)),
        ("RECIBO ENTREGA EDITAL TCE RJ.pdf", ("Documento", 4)),
        ("ESTRATEGIA DE CONTRATACAO.pdf", ("Documento", 4)),  # "TR" dentro de palavra
        ("RESPOSTA AO PEDIDO DE ESCLARECIMENTO.pdf", ("Documento", 4)),
        ("Publicacao_ATA PNCP.pdf", ("Documento", 4)),
        ("NOVO_TERMO DE REFERENCIA_ANEXO I E ANEXOS DO TR_0.pdf", ("Termo de Referência", 0)),
        ("NOVO_EDITAL_3.pdf", ("Edital", 2)),
        ("ATA DE REGISTRO DE PRECOS - MINUTA.pdf", ("Documento", 4)),
        ("ATA DE REGISTRO DE PRECOS - EXTRATO.pdf", ("Documento", 4)),
        ("ATA DE REGISTRO DE PRECOS.pdf", ("Documento", 4)),  # sem indicar assinatura
        ("ATA DE REGISTRO DE PRECOS MINUTA ASSINADA.pdf", ("Documento", 4)),
        ("PLANILHAS ANEXO V EDITAL E ANEXO IX DO TR_EMPRESA X.pdf", ("Documento", 4)),
        ("SEI_93753716_Estudo_Tecnico_Preliminar_Lote_1.pdf", ("Estudo Técnico Preliminar", 1)),
        (
            "SEI_141052575_Ata_de_Registro_de_Precos_010_2026_LOTE 1_ASSINADA.pdf",
            ("Ata de Registro de Preços", 3),
        ),
        ("SEI_RJ_SEI_430002_001510_2024_ATA de RP_Assinada.pdf", ("Ata de Registro de Preços", 3)),
        ("SEI_129112456_Ata_de_Abertura_Outsourcing.pdf", ("Documento", 4)),
        ("Publicacao Extrato de ATA de RP_STORAGE.pdf", ("Documento", 4)),
        ("SEI_1_Termo_de_Referencia_Lote_2.pdf", ("Termo de Referência", 0)),
    ],
)
def test_classifica_pelo_nome(nome, esperado):
    assert proderj.classificar(nome) == esperado


def test_limite_de_arquivos_por_processo(monkeypatch):
    monkeypatch.setattr(proderj, "MAX_ARQUIVOS_POR_PROCESSO", 3)
    pagina = "".join(f'<a href="{RAIZ}doc{n}.pdf">x</a>' for n in range(10))
    assert len(proderj.extrair_arquivos(pagina, 1)) == 3


@pytest.mark.parametrize(("texto", "esperado"), CASOS_CHAVE)
def test_chave_da_ata(texto, esperado):
    assert proderj.chave_da_ata(texto) == esperado


def _link(node: int) -> proderj.Link:
    return proderj.Link(
        f"430002/{node}/2025", node, proderj.URL_NODE.format(node), "t", "homologadas"
    )


async def test_pagina_que_falha_fica_sem_documentos_sem_derrubar_a_carga():
    async def baixar(client, url, params):
        if url.endswith("/2"):
            raise ErroValidacao("http", "404")
        return PAGINA_PROCESSO

    links = [_link(n) for n in (1, 2, 3)]
    por_node = await proderj.ler_arquivos(None, links, baixar, pausa=0)
    assert set(por_node) == {1, 3} and len(por_node[1]) == 8


async def test_mais_da_metade_das_paginas_falhando_e_erro_de_rede():
    async def baixar(client, url, params):
        raise ErroValidacao("http", "500")

    with pytest.raises(ErroValidacao) as erro:
        await proderj.ler_arquivos(None, [_link(1), _link(2)], baixar, pausa=0)
    assert erro.value.tipo == "rede"


async def test_site_que_muda_de_marcacao_e_erro_de_contrato():
    async def baixar(client, url, params):
        return "<html>nenhum documento aqui</html>"

    with pytest.raises(ErroValidacao) as erro:
        await proderj.ler_arquivos(None, [_link(1)], baixar, pausa=0)
    assert erro.value.tipo == "contrato"


async def test_baixa_a_pagina_de_cada_processo_pelo_cliente_http():
    pedidos = []

    def resposta(pedido: httpx.Request) -> httpx.Response:
        pedidos.append(str(pedido.url))
        return httpx.Response(200, text=PAGINA_PROCESSO)

    async with httpx.AsyncClient(transport=httpx.MockTransport(resposta)) as client:
        por_node = await proderj.ler_arquivos(client, [_link(1782)], pausa=0)
    assert pedidos == ["https://www.rj.gov.br/proderj/node/1782"]
    assert len(por_node[1782]) == 8


@pytest.mark.parametrize(
    "ruim",
    [
        "%2e%2e/%2e%2e/node/1.pdf",
        "%2E%2E/x.pdf",
        "a%2fb.pdf",
        "a%5cb.pdf",
        "../x.pdf",
        "a/../x.pdf",
        "a/./x.pdf",
        "a//x.pdf",
        "x.pdf?y=1",
        "x.pdf#frag",
        "x.pdf;jsessionid=1",
        "a\\b.pdf",
        "a%zz.pdf",
        "pasta/",
        "",
    ],
)
def test_url_de_arquivo_recusa_caminho_que_escapa_da_pasta(ruim):
    assert not url_de_arquivo_valida(RAIZ_ARQUIVOS + ruim)
    pagina = f'<a href="{RAIZ_ARQUIVOS}{ruim}">x</a>'
    assert proderj.extrair_arquivos(pagina, 1) == []


def test_url_de_arquivo_aceita_nome_normal_e_recusa_outra_origem():
    ok = RAIZ_ARQUIVOS + "arquivos-andamento/TERMO%20DE%20REFERENCIA_25.pdf"
    assert url_de_arquivo_valida(ok)
    assert not url_de_arquivo_valida(ok.replace("https://", "http://"))
    assert not url_de_arquivo_valida(ok.replace("www.rj.gov.br", "evil.example"))
    assert not url_de_arquivo_valida(None)
