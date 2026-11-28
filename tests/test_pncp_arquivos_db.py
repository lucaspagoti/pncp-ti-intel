"""Documentos da contratação no banco (migração 0013, ADR 0047): fila, publicação e views."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
import web_dados
from compras_mcp.errors import ComprasServerError
from test_pncp_arquivos import CASOS_CONTROLE

from pncp_ti.config import get_settings, web_dsn
from pncp_ti.fontes import pncp_arquivos as p
from pncp_ti.fontes.siga_csv import ErroValidacao

FIXTURES = Path(__file__).parent / "fixtures" / "pncp_arquivos"
COMPLETA = "00394452000103-2026-19022"
SO_EDITAL = "18715532000170-2024-175"
SEM_DOCUMENTO = "01367853000129-2025-38"


def fixture(nome: str):
    return json.loads((FIXTURES / nome).read_text(encoding="utf-8"))


def ata_pncp(carga, id_origem: str, controle: str | None) -> web_dados.Comando:
    return (
        "INSERT INTO atas (carga_id, id_origem, numero, objeto, orgao, status_origem, is_ti, "
        "vigente_na_origem, fim, numero_controle_pncp) "
        "VALUES (%s, %s, '1/2026', 'Notebooks', 'ORGAO X', 'Válida', true, true, %s, %s)",
        (carga, id_origem, web_dados.FIM, controle),
    )


@pytest.fixture
async def atas(conn_ingest):
    arp, siga = uuid4(), uuid4()
    comandos = [
        *(
            (
                "INSERT INTO cargas (id, fonte, data_referencia, status, ativa) "
                "VALUES (%s, %s, %s, 'concluida', true)",
                (carga, fonte, web_dados.HOJE),
            )
            for carga, fonte in ((arp, "compras_arp"), (siga, "siga_rj"))
        ),
        ata_pncp(arp, "A1", "00394452000103-1-019022/2026-000014"),
        ata_pncp(arp, "A2", "00394452000103-1-019022/2026-000015"),  # mesma compra de A1
        ata_pncp(arp, "A3", "18715532000170-1-000175/2024-000001"),
        ata_pncp(arp, "A4", "01367853000129-1-000038/2025-000014"),
        web_dados.ata(siga, "S1", "Ata do SIGA, sem número de controle"),
        web_dados.REFRESH,
    ]
    for comando, parametros in comandos:
        await conn_ingest.execute(comando, parametros)
    await conn_ingest.commit()


def api(respostas: dict[str, object]):
    async def consultar(compra: p.Compra):
        resposta = respostas[compra.chave]
        if isinstance(resposta, Exception):
            raise resposta
        return resposta

    return consultar


RESPOSTAS = {
    COMPLETA: fixture("compra_com_tr_etp.json"),
    SO_EDITAL: fixture("compra_so_edital.json"),
    SEM_DOCUMENTO: [],
}


async def web(nome_banco_teste: str, sql: str, params=()) -> list[tuple]:
    dsn = web_dsn(replace(get_settings(), postgres_db=nome_banco_teste))
    async with await psycopg.AsyncConnection.connect(dsn) as conn:
        return await (await conn.execute(sql, params)).fetchall()


@pytest.mark.parametrize(("controle", "esperado"), CASOS_CONTROLE)
async def test_funcao_sql_segue_a_regra_do_python(conn_ingest, controle, esperado):
    linha = await (await conn_ingest.execute("SELECT pncp_compra(%s) AS k", (controle,))).fetchone()
    assert linha["k"] == esperado


async def test_fila_traz_uma_compra_por_ata_vigente(conn_ingest, atas):
    universo, fila = await p.pendentes(conn_ingest)
    assert universo == sorted([COMPLETA, SO_EDITAL, SEM_DOCUMENTO]) == sorted(fila)


async def test_carga_publica_e_a_web_le_tr_primeiro(conn_ingest, atas, nome_banco_teste):
    contagens = await p.carregar(conn_ingest, api(RESPOSTAS), minutos=10)
    assert contagens["consultadas"] == 3 and contagens["falhas"] == 0
    assert contagens["documentos"] == 10 and contagens["compras_sem_documento"] == 1

    linhas = await web(
        nome_banco_teste,
        "SELECT tipo FROM v_ata_arquivos WHERE fonte = 'compras_arp' AND id_ata = 'A2' "
        "ORDER BY ordem, sequencial",
    )
    assert [t for (t,) in linhas][:3] == [
        "Termo de Referência",
        "Estudo Técnico Preliminar",
        "Edital",
    ]
    compras = await web(
        nome_banco_teste,
        "SELECT id_ata, cnpj, ano, sequencial, consultada FROM v_ata_compra ORDER BY id_ata",
    )
    assert compras == [
        ("A1", "00394452000103", 2026, 19022, True),
        ("A2", "00394452000103", 2026, 19022, True),
        ("A3", "18715532000170", 2024, 175, True),
        ("A4", "01367853000129", 2025, 38, True),
    ]


async def test_execucao_seguinte_so_consulta_o_que_falta(conn_ingest, atas):
    respostas = {**RESPOSTAS, SO_EDITAL: ComprasServerError("503")}
    await p.carregar(conn_ingest, api(respostas), minutos=10)
    _, fila = await p.pendentes(conn_ingest)
    assert fila == [SO_EDITAL]  # a que falhou; as outras estão em dia por 30 dias

    await conn_ingest.execute(
        "UPDATE pncp_compras_consultadas SET consultado_em = now() - interval '31 days' "
        "WHERE compra = %s",
        (COMPLETA,),
    )
    await conn_ingest.commit()
    _, fila = await p.pendentes(conn_ingest)
    assert fila == [SO_EDITAL, COMPLETA]  # a que falhou vem antes da que venceu


async def test_falha_da_compra_mantem_os_documentos_anteriores(conn_ingest, atas, nome_banco_teste):
    await p.carregar(conn_ingest, api(RESPOSTAS), minutos=10)
    await conn_ingest.execute(
        "UPDATE pncp_compras_consultadas SET consultado_em = now() - interval '31 days'"
    )
    await conn_ingest.commit()
    respostas = {**RESPOSTAS, COMPLETA: ComprasServerError("503")}
    await p.carregar(conn_ingest, api(respostas), minutos=10)
    linhas = await web(nome_banco_teste, "SELECT count(*) FROM v_ata_arquivos WHERE id_ata = 'A1'")
    assert linhas == [(7,)]


async def test_falha_geral_nao_publica_nada(conn_ingest, atas):
    respostas = dict.fromkeys(RESPOSTAS, ComprasServerError("503"))
    with pytest.raises(ErroValidacao):
        await p.carregar(conn_ingest, api(respostas), minutos=10)
    contagem = await (
        await conn_ingest.execute("SELECT count(*) AS n FROM pncp_compras_consultadas")
    ).fetchone()
    carga = await (
        await conn_ingest.execute(
            "SELECT status, erro_tipo FROM cargas WHERE fonte = %s", (p.FONTE,)
        )
    ).fetchone()
    assert contagem["n"] == 0 and carga == {"status": "falhou", "erro_tipo": "rede"}


async def test_compra_de_ata_que_saiu_da_base_e_removida(conn_ingest, atas):
    await p.carregar(conn_ingest, api(RESPOSTAS), minutos=10)
    await conn_ingest.execute("DELETE FROM atas WHERE id_origem = 'A3'")
    await conn_ingest.execute("SELECT atualizar_busca()")
    await conn_ingest.commit()
    contagens = await p.carregar(conn_ingest, api(RESPOSTAS), minutos=10)
    assert contagens["removidas"] == 1 and contagens["consultadas"] == 0
    restantes = await (
        await conn_ingest.execute(
            "SELECT count(*) AS n FROM pncp_arquivos WHERE compra = %s", (SO_EDITAL,)
        )
    ).fetchone()
    assert restantes["n"] == 0


async def test_carga_ativa_troca_e_nao_entra_no_rodape(conn_ingest, atas, nome_banco_teste):
    await p.carregar(conn_ingest, api(RESPOSTAS), minutos=10)
    await p.carregar(conn_ingest, api(RESPOSTAS), minutos=10)
    ativas = await (
        await conn_ingest.execute(
            "SELECT count(*) FILTER (WHERE ativa) AS ativas, count(*) AS total FROM cargas "
            "WHERE fonte = %s",
            (p.FONTE,),
        )
    ).fetchone()
    assert ativas == {"ativas": 1, "total": 2}
    fontes = await web(nome_banco_teste, "SELECT fonte FROM v_cargas_web")
    assert (p.FONTE,) not in fontes


async def test_url_fora_da_api_de_arquivos_e_recusada_pelo_banco(conn_ingest, atas):
    await p.carregar(conn_ingest, api(RESPOSTAS), minutos=10)
    with pytest.raises(psycopg.errors.CheckViolation):
        await conn_ingest.execute(
            "UPDATE pncp_arquivos SET url = 'javascript:alert(1)' WHERE compra = %s", (COMPLETA,)
        )
    await conn_ingest.rollback()


async def test_web_reader_so_le_as_views(nome_banco_teste):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        await web(nome_banco_teste, "SELECT * FROM pncp_arquivos")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        await web(nome_banco_teste, "SELECT * FROM pncp_compras_consultadas")
