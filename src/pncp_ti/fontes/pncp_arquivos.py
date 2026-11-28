"""Documentos da contratação no PNCP: Edital, TR, ETP e demais anexos (R7.1, ADR 0047).

Cada ata do ARP e da busca PNCP tem `numero_controle_pncp` (`CNPJ-1-SEQ/ANO-SEQATA`), que aponta
para a compra que a originou. A API pública de arquivos do PNCP (`/api/pncp`, sem chave) lista os
documentos dessa compra. Esta carga guarda só os metadados (tipo, título, data e URL de download);
nenhum arquivo é baixado.

São ~5,5 mil compras, uma requisição cada. A carga é incremental: em cada execução consulta, dentro
de um orçamento de tempo, as compras nunca consultadas, as que falharam e as consultadas há mais de
`REVISITAR_DIAS`. Tudo o que a execução leu é publicado numa transação só, no fim; se a API cair ou
mudar de formato no meio, nada é gravado e os documentos anteriores continuam valendo.

    python -m pncp_ti.fontes.pncp_arquivos                # consulta e grava
    python -m pncp_ti.fontes.pncp_arquivos --minutos 5    # orçamento menor
    python -m pncp_ti.fontes.pncp_arquivos --validar      # consulta 20 compras, sem gravar
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import psycopg
import structlog
from compras_mcp.clients.pncp import PNCPClient
from compras_mcp.errors import ComprasError, ComprasHTTPError, ComprasNotFoundError

from pncp_ti.config import get_settings
from pncp_ti.db import conectar
from pncp_ti.fontes.siga import _registrar_falha, tentar_trava_sessao
from pncp_ti.fontes.siga_csv import ErroValidacao

FONTE = "pncp_arquivos"
URL_API = "https://pncp.gov.br/api/pncp"
PREFIXO_URL = "https://pncp.gov.br/pncp-api/"  # o mesmo do CHECK em `pncp_arquivos` (0013)
REVISITAR_DIAS = 30
MINUTOS_PADRAO = 20.0
PAUSA = 0.5  # segundos entre consultas: ~1 req/s com a latência da API
TIMEOUT = 30.0
TENTATIVAS_HTTP = 2  # novas tentativas do cliente do compras-mcp em timeout, 5xx e 429
MAX_FALHAS_SEGUIDAS = 20  # a API caiu: para antes de gastar o orçamento
PISO_FALHAS = 0.5  # mais da metade das consultas falhou: não publica
AMOSTRA_VALIDAR = 20
CHAVE_TRAVA = "carga:pncp_arquivos"
LIMITE_TITULO = 300

log = structlog.get_logger()

# `CNPJ-1-SEQCOMPRA/ANO-SEQATA`; o `1` é o tipo "compra" no número de controle do PNCP. A mesma
# regra está em `pncp_compra()` (migração 0013); os testes comparam as duas.
_CONTROLE = re.compile(r"^([0-9]{14})-1-([0-9]{6})/([0-9]{4})-[0-9]{6}$")


@dataclass(frozen=True, slots=True)
class Compra:
    cnpj: str
    ano: int
    sequencial: int

    @property
    def chave(self) -> str:
        return f"{self.cnpj}-{self.ano}-{self.sequencial}"

    @property
    def caminho(self) -> str:
        return f"/v1/orgaos/{self.cnpj}/compras/{self.ano}/{self.sequencial}/arquivos"


@dataclass(frozen=True, slots=True)
class Arquivo:
    sequencial: int
    tipo_id: int | None
    tipo: str
    titulo: str
    url: str
    publicado_em: datetime | None


def compra_do_controle(controle: str | None) -> Compra | None:
    """`18715532000170-1-000175/2024-000001` -> compra 18715532000170, 2024, 175."""
    achado = _CONTROLE.match((controle or "").strip())
    if not achado:
        return None
    sequencial = int(achado.group(2))
    if sequencial == 0:
        return None
    return Compra(achado.group(1), int(achado.group(3)), sequencial)


def compra_da_chave(chave: str) -> Compra:
    cnpj, ano, sequencial = chave.split("-")
    return Compra(cnpj, int(ano), int(sequencial))


def _data(valor: Any) -> datetime | None:
    if not isinstance(valor, str) or not valor:
        return None
    try:
        return datetime.fromisoformat(valor)
    except ValueError:
        return None


def extrair_arquivos(resposta: Any, compra: Compra) -> list[Arquivo]:
    """Documentos ativos de uma compra; formato inesperado é erro de contrato (a API mudou)."""
    if not isinstance(resposta, list):
        raise ErroValidacao("contrato", f"{compra.chave}: resposta não é uma lista")
    arquivos: dict[int, Arquivo] = {}
    for bruto in resposta:
        if not isinstance(bruto, dict):
            raise ErroValidacao("contrato", f"{compra.chave}: documento não é um objeto")
        sequencial, url, tipo = (
            bruto.get("sequencialDocumento"),
            bruto.get("url"),
            bruto.get("tipoDocumentoNome"),
        )
        if type(sequencial) is not int or not isinstance(url, str) or not isinstance(tipo, str):
            raise ErroValidacao(
                "contrato", f"{compra.chave}: documento sem sequencial, url ou tipo"
            )
        if not url.startswith(PREFIXO_URL):
            raise ErroValidacao("contrato", f"{compra.chave}: url fora de {PREFIXO_URL}")
        if bruto.get("statusAtivo") is False:
            continue  # documento removido pelo órgão
        tipo_id = bruto.get("tipoDocumentoId")
        titulo = bruto.get("titulo")
        arquivos[sequencial] = Arquivo(
            sequencial=sequencial,
            tipo_id=tipo_id if type(tipo_id) is int else None,
            tipo=" ".join(tipo.split())[:LIMITE_TITULO] or "Documento",
            titulo=" ".join(titulo.split())[:LIMITE_TITULO] if isinstance(titulo, str) else "",
            url=url,
            publicado_em=_data(bruto.get("dataPublicacaoPncp")),
        )
    return sorted(arquivos.values(), key=lambda a: a.sequencial)


@dataclass(slots=True)
class Coleta:
    pendentes: int
    universo: list[str]
    lidas: dict[str, list[Arquivo]]
    falhas: dict[str, str]


Consultar = Callable[[Compra], Awaitable[Any]]


async def pendentes(conn: psycopg.AsyncConnection) -> tuple[list[str], list[str]]:
    """(todas as compras das atas vigentes, as que precisam de consulta, na ordem de prioridade)."""
    cur = await conn.execute(
        "SELECT DISTINCT pncp_compra(numero_controle_pncp) AS compra FROM v_atas_ti_vigentes "
        "WHERE pncp_compra(numero_controle_pncp) IS NOT NULL"
    )
    universo = sorted(linha["compra"] for linha in await cur.fetchall())
    cur = await conn.execute(
        "SELECT u.compra FROM unnest(%s::text[]) AS u(compra) "
        "LEFT JOIN pncp_compras_consultadas c ON c.compra = u.compra "
        "WHERE c.compra IS NULL OR c.status = 'falhou' "
        "   OR c.consultado_em < now() - make_interval(days => %s) "
        "ORDER BY c.consultado_em IS NOT NULL, c.status = 'ok', c.consultado_em, u.compra",
        (universo, REVISITAR_DIAS),
    )
    return universo, [linha["compra"] for linha in await cur.fetchall()]


async def coletar(
    consultar: Consultar,
    universo: list[str],
    fila: list[str],
    minutos: float,
    pausa: float = PAUSA,
    relogio: Callable[[], float] = time.monotonic,
) -> Coleta:
    """Consulta a fila até acabar o orçamento; falha isolada fica para a próxima execução."""
    prazo = relogio() + minutos * 60
    coleta = Coleta(len(fila), universo, {}, {})
    seguidas = 0
    for chave in fila:
        if relogio() >= prazo:
            break
        compra = compra_da_chave(chave)
        try:
            resposta = await consultar(compra)
        except ComprasNotFoundError:
            resposta = []  # compra sem nenhum documento publicado
        except ComprasError as exc:
            coleta.falhas[chave] = f"{type(exc).__name__}: {str(exc)[:200]}"
            seguidas += 1
            if seguidas >= MAX_FALHAS_SEGUIDAS:
                raise ErroValidacao(
                    "rede", f"{seguidas} consultas seguidas falharam; a API parece fora do ar"
                ) from exc
            await asyncio.sleep(pausa)
            continue
        seguidas = 0
        coleta.lidas[chave] = extrair_arquivos(resposta, compra)
        await asyncio.sleep(pausa)
    consultadas = len(coleta.lidas) + len(coleta.falhas)
    if consultadas and len(coleta.falhas) > PISO_FALHAS * consultadas:
        raise ErroValidacao(
            "rede", f"{len(coleta.falhas)} de {consultadas} consultas falharam; nada publicado"
        )
    return coleta


async def publicar(conn: psycopg.AsyncConnection, coleta: Coleta, carga_id: UUID) -> dict:
    """Grava tudo o que a execução leu numa transação, e só então troca a carga ativa."""
    async with conn.transaction():
        bloqueio = await (
            await conn.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0)) AS ok", (CHAVE_TRAVA,)
            )
        ).fetchone()
        if not bloqueio["ok"]:
            raise ErroValidacao("concorrente", "outra carga de documentos está em andamento")
        hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
        await conn.execute(
            "INSERT INTO cargas (id, fonte, data_referencia, status) "
            "VALUES (%s, %s, %s, 'em_andamento')",
            (carga_id, FONTE, hoje),
        )
        async with conn.cursor() as cur:
            for chave, arquivos in coleta.lidas.items():
                await cur.execute(
                    "INSERT INTO pncp_compras_consultadas "
                    "(compra, consultado_em, status, arquivos, erro, ultimo_ok) "
                    "VALUES (%s, now(), 'ok', %s, NULL, now()) "
                    "ON CONFLICT (compra) DO UPDATE SET consultado_em = now(), status = 'ok', "
                    "arquivos = EXCLUDED.arquivos, erro = NULL, ultimo_ok = now()",
                    (chave, len(arquivos)),
                )
                await cur.execute("DELETE FROM pncp_arquivos WHERE compra = %s", (chave,))
                await cur.executemany(
                    "INSERT INTO pncp_arquivos "
                    "(compra, sequencial, tipo_id, tipo, titulo, url, publicado_em) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    [
                        (chave, a.sequencial, a.tipo_id, a.tipo, a.titulo, a.url, a.publicado_em)
                        for a in arquivos
                    ],
                )
            for chave, erro in coleta.falhas.items():
                # Mantém os documentos e o `ultimo_ok` anteriores: a falha só agenda nova consulta.
                await cur.execute(
                    "INSERT INTO pncp_compras_consultadas (compra, consultado_em, status, erro) "
                    "VALUES (%s, now(), 'falhou', %s) "
                    "ON CONFLICT (compra) DO UPDATE SET consultado_em = now(), "
                    "status = 'falhou', erro = EXCLUDED.erro",
                    (chave, erro),
                )
        removidas = 0
        if coleta.universo:
            # Compras cujas atas venceram ou saíram da base: os documentos não aparecem mais.
            cur = await conn.execute(
                "DELETE FROM pncp_compras_consultadas WHERE NOT (compra = ANY(%s))",
                (coleta.universo,),
            )
            removidas = cur.rowcount
        resumo = await (
            await conn.execute(
                "SELECT count(*) FILTER (WHERE status = 'ok') AS em_dia, "
                "count(*) FILTER (WHERE status = 'ok' AND arquivos = 0) AS sem_documento, "
                "(SELECT count(*) FROM pncp_arquivos) AS documentos "
                "FROM pncp_compras_consultadas"
            )
        ).fetchone()
        contagens = {
            "compras": len(coleta.universo),
            "pendentes": coleta.pendentes,
            "consultadas": len(coleta.lidas),
            "falhas": len(coleta.falhas),
            "removidas": removidas,
            "compras_consultadas": resumo["em_dia"],
            "compras_sem_documento": resumo["sem_documento"],
            "documentos": resumo["documentos"],
        }
        await conn.execute(
            "UPDATE cargas SET ativa = false, status = 'substituida' WHERE fonte = %s AND ativa",
            (FONTE,),
        )
        await conn.execute(
            "UPDATE cargas SET ativa = true, status = 'concluida', concluido_em = now(), "
            "contagens = %s WHERE id = %s",
            (json.dumps(contagens), carga_id),
        )
    return contagens


def _cliente() -> PNCPClient:
    return PNCPClient(base_url=URL_API, timeout=TIMEOUT, max_retries=TENTATIVAS_HTTP)


def _consultor(client: PNCPClient) -> Consultar:
    async def consultar(compra: Compra) -> Any:
        try:
            return await client.get_json(compra.caminho)
        except ComprasHTTPError as exc:
            # A compra sem documento responde 204, sem corpo; o compras-mcp lê isso como "resposta
            # não JSON". Confirma o 204 numa segunda chamada, no mesmo cliente, antes de aceitar.
            if not str(exc).startswith("Resposta nao-JSON"):
                raise
            resposta = await (await client._ensure_client()).get(compra.caminho)
            if resposta.status_code == 204:
                return []
            raise

    return consultar


async def carregar(conn: psycopg.AsyncConnection, consultar: Consultar, minutos: float) -> dict:
    """Consulta e publica; qualquer falha fica em `cargas` e deixa os documentos anteriores."""
    carga_id = uuid4()
    try:
        universo, fila = await pendentes(conn)
        await conn.commit()  # não segura transação aberta durante a coleta
        coleta = await coletar(consultar, universo, fila, minutos)
        return await publicar(conn, coleta, carga_id)
    except Exception as exc:
        await _registrar_falha(conn, carga_id, exc, {}, fonte=FONTE)
        raise


async def principal(argumentos: argparse.Namespace) -> int:
    conn: psycopg.AsyncConnection | None = None
    try:
        conn = await conectar(get_settings())
        async with _cliente() as client:
            consultar = _consultor(client)
            if argumentos.validar:
                universo, fila = await pendentes(conn)
                coleta = await coletar(consultar, universo, fila[:AMOSTRA_VALIDAR], minutos=10)
                tipos: dict[str, int] = {}
                for arquivos in coleta.lidas.values():
                    for tipo in {a.tipo for a in arquivos}:
                        tipos[tipo] = tipos.get(tipo, 0) + 1
                log.info(
                    "pncp_arquivos_validado",
                    compras=len(universo),
                    pendentes=len(fila),
                    lidas=len(coleta.lidas),
                    falhas=len(coleta.falhas),
                    tipos=tipos,
                )
                return 0
            if not await tentar_trava_sessao(conn, CHAVE_TRAVA):
                raise ErroValidacao("concorrente", "outra execução de documentos já está rodando")
            contagens = await carregar(conn, consultar, argumentos.minutos)
            log.info("pncp_arquivos_carga", **contagens)
            return 0
    except ErroValidacao as exc:
        log.error("pncp_arquivos_falha", tipo=exc.tipo, mensagem=str(exc))
        return 1
    except Exception as exc:
        log.error(
            "pncp_arquivos_falha", tipo=type(exc).__name__, sqlstate=getattr(exc, "sqlstate", None)
        )
        return 1
    finally:
        if conn is not None:
            await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Documentos das contratações no PNCP.")
    parser.add_argument("--validar", action="store_true", help="consulta 20 compras, sem gravar")
    parser.add_argument(
        "--minutos",
        type=float,
        default=MINUTOS_PADRAO,
        help=f"orçamento de tempo da coleta (padrão {MINUTOS_PADRAO:g})",
    )
    raise SystemExit(asyncio.run(principal(parser.parse_args())))


if __name__ == "__main__":
    main()
