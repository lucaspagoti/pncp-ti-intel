"""Links das contratações do PRODERJ: o endereço da página no site do órgão (ADR 0042).

O PRODERJ não tem API. O site publica as licitações em seis listas (`homologadas`, `andamento`,
`realizadas`, `canceladas`, `desertas`, `fracassadas`), cada processo numa página `node/N` cujo
título traz o número do processo SEI. Esta carga lê as listas, casa o processo SEI com o das atas
do SIGA e grava só o endereço (`proderj_links`). Vigência, órgão e itens continuam vindo do SIGA.

Cada página de processo lista também os documentos da licitação (edital, TR, ETP, ata assinada
etc.) como arquivos de `rj.gov.br/proderj/sites/default/files/` (R7.3, ADR 0049). A carga os lê
e guarda só o endereço, o nome e o tipo; o arquivo não é baixado nem copiado.

A troca é atômica, como nas outras fontes: uma falha deixa os links anteriores no ar.

    python -m pncp_ti.fontes.proderj             # lê o site e grava
    python -m pncp_ti.fontes.proderj --validar   # lê e conta, sem gravar
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import re
import unicodedata
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import unquote
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import psycopg
import structlog

from pncp_ti.config import get_settings
from pncp_ti.db import conectar
from pncp_ti.fontes.siga import _registrar_falha, tentar_trava_sessao
from pncp_ti.fontes.siga_csv import ErroValidacao

FONTE = "proderj"
URL_BASE = "https://www.rj.gov.br"
URL_NODE = URL_BASE + "/proderj/node/{}"
# Da mais para a menos prioritária: o mesmo processo SEI pode aparecer em duas listas (um pregão
# fracassado e refeito), e a homologada é a que originou a ata.
LISTAS = ("homologadas", "andamento", "realizadas", "canceladas", "desertas", "fracassadas")
POR_PAGINA = 50
MAX_PAGINAS = 10  # por lista; a maior (realizadas) tem 4 páginas de 50
LIMITE_BYTES = 8 * 1024 * 1024
TENTATIVAS = 3
TIMEOUT = 30.0
PISO_RELATIVO = 0.5
PAUSA = 0.7  # entre páginas de processo; o site é de um órgão público, sem pressa
MAX_ARQUIVOS_POR_PROCESSO = 200
PISO_PAGINAS = 0.5  # fração mínima de páginas de processo lidas; abaixo disso a carga falha
RAIZ_ARQUIVOS = URL_BASE + "/proderj/sites/default/files/"
EXTENSOES = frozenset({"pdf", "doc", "docx", "odt", "xls", "xlsx", "ods", "zip", "rar", "7z"})
CHAVE_TRAVA = "carga:proderj"
CLIENTE = "pncp-ti-intel/1.0"  # nome genérico, sem dados do dono

log = structlog.get_logger()

# Classes explícitas, iguais às de `proderj_processo()` na migração 0012: `\s` e `\d` mudam com a
# collation (Postgres) e com Unicode (Python), e as duas regras precisam concordar (QA-W10-01).
_ESPACO = "[ \\t\\r\\n\\u00a0\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]"
_PROCESSO = re.compile(
    rf"(430002){_ESPACO}*/{_ESPACO}*0*([0-9]+){_ESPACO}*/+{_ESPACO}*([0-9]{{4}})"
)
# O título de cada processo, no campo `views-field-title` da lista; o resto da página (menu,
# rodapé, corpo do resumo) não entra, e uma mudança de marcação vira erro de contrato.
_LINK = re.compile(
    r'views-field-title"[^>]*>\s*<span class="field-content">\s*'
    r'<a\s[^>]*href="[^"]*?/node/(\d+)"[^>]*>(.*?)</a>',
    re.S,
)
_TAGS = re.compile(r"<[^>]+>")


@dataclass(frozen=True, slots=True)
class Entrada:
    node_id: int
    titulo: str
    lista: str


@dataclass(frozen=True, slots=True)
class Link:
    processo: str
    node_id: int
    url: str
    titulo: str
    lista: str


def normalizar_processo(texto: str | None) -> str | None:
    """`SEI-430002/000030/2024` -> `430002/30/2024`; mesma regra de `proderj_processo()` (0012)."""
    achado = _PROCESSO.search(texto or "")
    if not achado:
        return None
    numero = achado.group(2).lstrip("0")
    return f"{achado.group(1)}/{numero}/{achado.group(3)}" if numero else None


def extrair_lista(pagina: str, lista: str) -> tuple[list[Entrada], bool]:
    """Processos de uma página de lista e se há uma próxima (`pager__item--next`)."""
    entradas: dict[int, Entrada] = {}
    for achado in _LINK.finditer(pagina):
        titulo = " ".join(html.unescape(_TAGS.sub(" ", achado.group(2))).split())
        node = int(achado.group(1))
        if titulo and node not in entradas:
            entradas[node] = Entrada(node, titulo, lista)
    return list(entradas.values()), "pager__item--next" in pagina


def consolidar(entradas: list[Entrada]) -> dict[str, Link]:
    """Um link por processo SEI: a lista de maior prioridade e, nela, o `node` mais novo."""
    escolhidos: dict[str, Link] = {}
    for e in entradas:
        processo = normalizar_processo(e.titulo)
        if processo is None:
            continue
        atual = escolhidos.get(processo)
        chave = (LISTAS.index(e.lista), -e.node_id)
        if atual is None or chave < (LISTAS.index(atual.lista), -atual.node_id):
            escolhidos[processo] = Link(
                processo, e.node_id, URL_NODE.format(e.node_id), e.titulo[:400], e.lista
            )
    return escolhidos


@dataclass(frozen=True, slots=True)
class Arquivo:
    node_id: int
    sequencia: int
    tipo: str
    ordem: int
    titulo: str
    url: str


# Tipos que o cartão põe primeiro, na ordem: o resto é "Documento" (ordem 4).
TIPOS = ("Termo de Referência", "Estudo Técnico Preliminar", "Edital", "Ata de Registro de Preços")
_HREF = re.compile(r'href="([^"]+)"', re.I)
# O tipo vem do começo do nome (depois de "SEI 123 " e de "ANEXO II "): "PLANILHAS ... DO TR" é
# planilha, não o TR.
_INICIO = re.compile(
    r"^(?:(?:NOVO|NOVA|RETIFICAD[OA]|ATUALIZAD[OA]|REVISAD[OA]) )?"
    r"(?:SEI(?: RJ)?(?: SEI)? )?(?:[0-9]+ )*(?:ANEXO [IVX]+[ -]+)?"
)
_ETP = re.compile(r"(ESTUDO TECNICO PRELIMINAR|ETP(?![A-Z]))")
_TR = re.compile(r"(TERMO DE REFERENCIA|TR(?![A-Z]))")


def chave_da_ata(texto: str | None) -> str | None:
    """`0005/2025/403200-01`, `Ata nº 0005/2025/403200-01/2025` -> `5/2025/403200-01`.

    Mesma regra de `ata_numero_chave()` (0015): casa a ata do SIGA com a do PNCP.
    """
    achado = re.search(r"([0-9]{1,6})/([0-9]{4})/([0-9]{6}-[0-9]{2})", texto or "")
    if not achado or not achado.group(1).lstrip("0"):
        return None
    return f"{achado.group(1).lstrip('0')}/{achado.group(2)}/{achado.group(3)}"


def _sem_acento(texto: str) -> str:
    base = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in base if not unicodedata.combining(c)).upper()


def classificar(nome: str) -> tuple[str, int]:
    """(tipo, ordem) pelo nome do arquivo. Nome é texto de terceiro: só casa padrões fixos."""
    n = _sem_acento(nome).replace("_", " ")
    if n.startswith(
        ("MINUTA", "TELA", "RECIBO", "PUBLICA", "MODELO", "SOLIC", "RESPOSTA", "EXTRATO")
    ):
        return "Documento", 4
    inicio = n[_INICIO.match(n).end() :]
    if _ETP.match(inicio):
        return TIPOS[1], 1
    if _TR.match(inicio):
        return TIPOS[0], 0
    if inicio.startswith("EDITAL"):
        return TIPOS[2], 2
    if n.startswith("ATA DE REGISTRO") or (
        re.search(r"ATA DE (REGISTRO DE PRECOS|RP)", n) and "ASSINAD" in n
    ):
        return TIPOS[3], 3
    return "Documento", 4


def extrair_arquivos(pagina: str, node_id: int) -> list[Arquivo]:
    """Documentos de uma página de processo: só links sob `RAIZ_ARQUIVOS`, sem repetir."""
    vistos: dict[str, Arquivo] = {}
    for bruto in _HREF.findall(pagina):
        url = html.unescape(bruto)
        if url.startswith("/proderj/"):
            url = URL_BASE + url
        if not url.startswith(RAIZ_ARQUIVOS) or url in vistos:
            continue
        nome = unquote(url.rsplit("/", 1)[-1])
        base, _, extensao = nome.rpartition(".")
        if not base or extensao.lower() not in EXTENSOES or ".." in url or "#" in url:
            continue
        tipo, ordem = classificar(nome)
        vistos[url] = Arquivo(node_id, len(vistos) + 1, tipo, ordem, base.strip()[:300], url)
        if len(vistos) >= MAX_ARQUIVOS_POR_PROCESSO:
            break
    return list(vistos.values())


class _Transitorio(Exception):
    pass


async def _baixar(client: httpx.AsyncClient, url: str, params: dict[str, str]) -> str:
    ultimo: Exception | None = None
    for tentativa in range(1, TENTATIVAS + 1):
        try:
            async with client.stream("GET", url, params=params) as resposta:
                if resposta.status_code >= 500:
                    raise _Transitorio(f"HTTP {resposta.status_code}")
                if resposta.status_code != 200:
                    raise ErroValidacao("http", f"{url}: HTTP {resposta.status_code}")
                corpo = bytearray()
                async for bloco in resposta.aiter_bytes(1 << 16):
                    corpo += bloco
                    if len(corpo) > LIMITE_BYTES:
                        raise ErroValidacao("tamanho", f"{url}: acima do limite")
            return corpo.decode("utf-8", errors="replace")
        except (_Transitorio, httpx.TransportError) as exc:
            ultimo = exc
            log.warning("proderj_retry", url=url, tentativa=tentativa, erro=str(exc)[:120])
            if tentativa < TENTATIVAS:
                await asyncio.sleep(2.0 * tentativa)
    raise ErroValidacao("rede", f"{url}: falhou após {TENTATIVAS} tentativas: {ultimo}")


async def ler_site(
    client: httpx.AsyncClient,
    baixar: Callable[..., Awaitable[str]] = _baixar,
) -> list[Entrada]:
    """Percorre as seis listas, página a página, até acabar a paginação."""
    entradas: list[Entrada] = []
    for lista in LISTAS:
        for numero in range(MAX_PAGINAS):
            pagina = await baixar(
                client,
                f"{URL_BASE}/proderj/{lista}",
                {"items_per_page": str(POR_PAGINA), "page": str(numero)},
            )
            achadas, ha_proxima = extrair_lista(pagina, lista)
            entradas += achadas
            if not achadas or not ha_proxima:
                break
        else:
            raise ErroValidacao("contrato", f"lista {lista}: mais de {MAX_PAGINAS} páginas")
    return entradas


async def ler_arquivos(
    client: httpx.AsyncClient,
    links: Iterable[Link],
    baixar: Callable[..., Awaitable[str]] = _baixar,
    pausa: float = PAUSA,
) -> dict[int, list[Arquivo]]:
    """Lê a página de cada processo. Uma página que falha só fica sem documentos; falhar em mais
    da metade (ou o site trocar de marcação e nenhuma página trazer arquivo) é erro da carga."""
    por_node: dict[int, list[Arquivo]] = {}
    links = list(links)
    falhas = 0
    for indice, link in enumerate(links):
        if indice and pausa:
            await asyncio.sleep(pausa)
        try:
            pagina = await baixar(client, link.url, {})
        except ErroValidacao as exc:
            falhas += 1
            log.warning("proderj_pagina_falhou", node=link.node_id, tipo=exc.tipo)
            continue
        por_node[link.node_id] = extrair_arquivos(pagina, link.node_id)
    if links and len(links) - falhas < PISO_PAGINAS * len(links):
        raise ErroValidacao("rede", f"{falhas} de {len(links)} páginas de processo falharam")
    if por_node and not any(por_node.values()):
        raise ErroValidacao("contrato", "nenhuma página de processo trouxe documento")
    return por_node


def validar(entradas: list[Entrada]) -> dict[str, Link]:
    """Contrato mínimo do site: a lista de homologadas nunca fica vazia; sem isso, o HTML mudou."""
    if not any(e.lista == "homologadas" for e in entradas):
        raise ErroValidacao("contrato", "nenhum processo na lista de homologadas")
    links = consolidar(entradas)
    if not links:
        raise ErroValidacao("contrato", "nenhum processo SEI reconhecido nos títulos")
    return links


async def publicar(
    conn: psycopg.AsyncConnection,
    links: dict[str, Link],
    entradas: int,
    carga_id: UUID,
    arquivos: dict[int, list[Arquivo]] | None = None,
) -> dict[str, int]:
    arquivos = arquivos or {}
    contagens = {
        "entradas": entradas,
        "processos": len(links),
        "processos_com_documentos": sum(1 for v in arquivos.values() if v),
        "documentos": sum(len(v) for v in arquivos.values()),
    }
    async with conn.transaction():
        bloqueio = await (
            await conn.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0)) AS ok", (CHAVE_TRAVA,)
            )
        ).fetchone()
        if not bloqueio["ok"]:
            raise ErroValidacao("concorrente", "outra carga do PRODERJ está em andamento")
        ativa = await (
            await conn.execute(
                "SELECT id, contagens FROM cargas WHERE fonte = %s AND ativa", (FONTE,)
            )
        ).fetchone()
        anteriores = int((ativa or {"contagens": {}})["contagens"].get("processos", 0))
        if anteriores and len(links) < PISO_RELATIVO * anteriores:
            raise ErroValidacao(
                "queda_volume", f"processos: {len(links)} contra {anteriores} na carga ativa"
            )
        hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
        await conn.execute(
            "INSERT INTO cargas (id, fonte, data_referencia, status) "
            "VALUES (%s, %s, %s, 'em_andamento')",
            (carga_id, FONTE, hoje),
        )
        async with conn.cursor() as cur:
            await cur.executemany(
                "INSERT INTO proderj_links (carga_id, processo, node_id, url, titulo, lista) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                [
                    (carga_id, k.processo, k.node_id, k.url, k.titulo, k.lista)
                    for k in links.values()
                ],
            )
        validos = {k.node_id for k in links.values()}
        async with conn.cursor() as cur:
            await cur.executemany(
                "INSERT INTO proderj_arquivos (carga_id, node_id, sequencia, tipo, ordem, titulo, "
                "url) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [
                    (carga_id, a.node_id, a.sequencia, a.tipo, a.ordem, a.titulo, a.url)
                    for node, lista in arquivos.items()
                    if node in validos
                    for a in lista
                ],
            )
        if ativa:
            await conn.execute(
                "UPDATE cargas SET ativa = false, status = 'substituida' WHERE id = %s",
                (ativa["id"],),
            )
            await conn.execute("DELETE FROM proderj_links WHERE carga_id = %s", (ativa["id"],))
            await conn.execute("DELETE FROM proderj_arquivos WHERE carga_id = %s", (ativa["id"],))
        await conn.execute(
            "UPDATE cargas SET ativa = true, status = 'concluida', concluido_em = now(), "
            "contagens = %s WHERE id = %s",
            (json.dumps(contagens), carga_id),
        )
    return contagens


async def carregar(conn: psycopg.AsyncConnection, client: httpx.AsyncClient) -> dict[str, int]:
    """Lê o site e publica; qualquer falha fica em `cargas` e deixa os links anteriores no ar."""
    carga_id = uuid4()
    try:
        entradas = await ler_site(client)
        links = validar(entradas)
        arquivos = await ler_arquivos(client, links.values())
        return await publicar(conn, links, len(entradas), carga_id, arquivos)
    except Exception as exc:
        await _registrar_falha(conn, carga_id, exc, {}, fonte=FONTE)
        raise


def _cliente() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=TIMEOUT, follow_redirects=True, headers={"User-Agent": CLIENTE}
    )


async def principal(argumentos: argparse.Namespace) -> int:
    conn: psycopg.AsyncConnection | None = None
    try:
        async with _cliente() as client:
            if argumentos.validar:
                entradas = await ler_site(client)
                links = validar(entradas)
                por_lista: dict[str, int] = {}
                for k in links.values():
                    por_lista[k.lista] = por_lista.get(k.lista, 0) + 1
                log.info(
                    "proderj_validado", entradas=len(entradas), processos=len(links), **por_lista
                )
                return 0
            conn = await conectar(get_settings())
            if not await tentar_trava_sessao(conn, CHAVE_TRAVA):
                raise ErroValidacao("concorrente", "outra execução do PRODERJ já está rodando")
            contagens = await carregar(conn, client)
            log.info("proderj_carga", **contagens)
            return 0
    except ErroValidacao as exc:
        log.error("proderj_falha", tipo=exc.tipo, mensagem=str(exc))
        return 1
    except Exception as exc:
        log.error("proderj_falha", tipo=type(exc).__name__, sqlstate=getattr(exc, "sqlstate", None))
        return 1
    finally:
        if conn is not None:
            await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Links das contratações no site do PRODERJ.")
    parser.add_argument("--validar", action="store_true", help="lê o site e conta, sem gravar")
    raise SystemExit(asyncio.run(principal(parser.parse_args())))


if __name__ == "__main__":
    main()
