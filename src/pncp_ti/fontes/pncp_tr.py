"""O TR separado do Edital (R7.2, ADR 0048).

A maioria das compras publica só o Edital, com o TR dentro (Anexo I). Para cada compra sem TR
próprio, esta carga baixa o Edital, localiza o TR (`pncp_tr_leitor`, num subprocesso isolado) e
guarda um PDF só com as páginas dele em `data/tr/<sha256>.pdf`. O banco guarda os metadados
(`pncp_tr`, migração 0014). Os arquivos são derivados e regeneráveis: não entram no backup.

A carga é incremental, com orçamento de tempo. Uma compra é lida de novo quando nunca foi avaliada,
quando o Edital mudou no PNCP (retificação), quando a regra de localização evoluiu (`VERSAO`) ou
quando a leitura anterior falhou. Os arquivos novos são gravados antes do commit e os que ninguém
mais referencia só são apagados depois dele: uma falha no meio deixa a versão anterior inteira.

    python -m pncp_ti.fontes.pncp_tr                 # lê e grava
    python -m pncp_ti.fontes.pncp_tr --minutos 5     # orçamento menor
    python -m pncp_ti.fontes.pncp_tr --validar       # lê 10 compras, sem gravar
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import psycopg
import structlog

from pncp_ti.config import get_settings
from pncp_ti.db import conectar
from pncp_ti.fontes.pncp_arquivos import PREFIXO_URL
from pncp_ti.fontes.pncp_tr_leitor import (
    LIMITE_ARQUIVO,
    VERSAO,
    Resultado,
    executar_isolado,
)
from pncp_ti.fontes.siga import _registrar_falha, tentar_trava_sessao
from pncp_ti.fontes.siga_csv import ErroValidacao
from pncp_ti.tr_arquivo import EXTENSAO, caminho_do_arquivo

FONTE = "pncp_tr"
MINUTOS_PADRAO = 30.0
PAUSA = 0.5  # segundos entre downloads
CONCORRENCIA = 3  # leituras em paralelo: CPU pura (~100 MB cada); o homelab tem 4 CPUs e 3,2 GB
TIMEOUT = httpx.Timeout(60.0, connect=15.0)
TENTATIVAS_DOWNLOAD = 2
MAX_FALHAS_SEGUIDAS = 20  # o PNCP caiu: para antes de gastar o orçamento
PISO_FALHAS = 0.5  # mais da metade dos downloads falhou: não publica
MAX_CANDIDATOS = 2  # Editais tentados por compra: o original e o mais recente
MAX_TENTATIVAS_FALHA = 5  # leituras `falhou` repetidas até desistir da compra (até uma mudança)
AMOSTRA_VALIDAR = 10
CHAVE_TRAVA = "carga:pncp_tr"

log = structlog.get_logger()


@dataclass(frozen=True, slots=True)
class Edital:
    sequencial: int
    url: str
    publicado_em: datetime | None


@dataclass(slots=True)
class Pendente:
    compra: str
    assinatura: str
    editais: list[Edital]  # na ordem em que serão tentados
    tentativas: int = 0


@dataclass(slots=True)
class Avaliacao:
    compra: str
    assinatura: str
    doc_sequencial: int | None
    resultado: Resultado
    sha256: str | None = None
    tentativas: int = 1


@dataclass(slots=True)
class Coleta:
    pendentes: int
    avaliadas: dict[str, Avaliacao] = field(default_factory=dict)
    falhas_rede: dict[str, str] = field(default_factory=dict)
    arquivos_novos: set[str] = field(default_factory=set)


class ArquivoGrande(Exception):
    """O arquivo passa do limite de download; a compra vira `grande_demais`."""


Baixar = Callable[[str], Awaitable[bytes]]
Ler = Callable[[bytes], Awaitable[Resultado]]


def assinatura_dos_editais(editais: list[tuple[int, datetime | None]]) -> str:
    base = "|".join(f"{seq}:{pub.isoformat() if pub else ''}" for seq, pub in sorted(editais))
    return hashlib.sha256(base.encode()).hexdigest()[:32]


def ordenar_candidatos(editais: list[Edital]) -> list[Edital]:
    """O Edital original primeiro (é o que costuma trazer os anexos), depois o mais recente."""
    por_sequencial = sorted(editais, key=lambda e: e.sequencial)
    if not por_sequencial:
        return []
    ordem = [por_sequencial[0]]
    for edital in sorted(
        por_sequencial[1:],
        key=lambda e: (e.publicado_em or datetime.min, e.sequencial),
        reverse=True,
    ):
        ordem.append(edital)
    return ordem[:MAX_CANDIDATOS]


async def pendentes(conn: psycopg.AsyncConnection) -> list[Pendente]:
    """Compras das atas vigentes, sem TR próprio, com Edital, que precisam de leitura."""
    cur = await conn.execute(
        """
        WITH universo AS (
            SELECT DISTINCT pncp_compra(numero_controle_pncp) AS compra
            FROM v_atas_ti_vigentes WHERE pncp_compra(numero_controle_pncp) IS NOT NULL
        ), editais AS (
            SELECT a.compra, array_agg(a.sequencial ORDER BY a.sequencial) AS sequenciais,
                   array_agg(a.url ORDER BY a.sequencial) AS urls,
                   array_agg(a.publicado_em ORDER BY a.sequencial) AS publicacoes
            FROM pncp_arquivos a JOIN universo u ON u.compra = a.compra
            WHERE a.tipo = 'Edital'
              AND NOT EXISTS (
                  SELECT 1 FROM pncp_arquivos t WHERE t.compra = a.compra
                  AND t.tipo IN ('Termo de Referência', 'Projeto Básico'))
            GROUP BY a.compra
        )
        SELECT e.compra, e.sequenciais, e.urls, e.publicacoes, t.situacao, t.edital_assinatura,
               t.versao, t.tentativas, t.extraido_em
        FROM editais e LEFT JOIN pncp_tr t ON t.compra = e.compra
        ORDER BY t.compra IS NOT NULL, t.situacao = 'falhou', t.extraido_em NULLS FIRST,
                 md5(e.compra)
        """
    )
    fila: list[Pendente] = []
    for linha in await cur.fetchall():
        editais = [
            Edital(s, u, p)
            for s, u, p in zip(
                linha["sequenciais"], linha["urls"], linha["publicacoes"], strict=True
            )
            if u.startswith(PREFIXO_URL)
        ]
        if not editais:
            continue
        assinatura = assinatura_dos_editais([(e.sequencial, e.publicado_em) for e in editais])
        if linha["situacao"] is not None:
            igual = linha["edital_assinatura"] == assinatura and linha["versao"] == VERSAO
            tentativas = linha["tentativas"]
            if igual and linha["situacao"] != "falhou":
                continue
            if igual and linha["situacao"] == "falhou" and tentativas >= MAX_TENTATIVAS_FALHA:
                continue
        else:
            tentativas = 0
        fila.append(Pendente(linha["compra"], assinatura, ordenar_candidatos(editais), tentativas))
    return fila


def gravar_arquivo(pasta: Path, conteudo: bytes, formato: str) -> str:
    """Grava `conteudo` como `<sha256>.<ext>` (temporário + rename) e devolve o sha256."""
    pasta.mkdir(parents=True, exist_ok=True)
    sha256 = hashlib.sha256(conteudo).hexdigest()
    destino = caminho_do_arquivo(pasta, sha256, formato)
    if destino.exists():
        return sha256
    temporario = pasta / f".{sha256}.{uuid4().hex}.tmp"
    try:
        with open(temporario, "wb") as f:
            f.write(conteudo)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporario, destino)
    finally:
        temporario.unlink(missing_ok=True)
    return sha256


PRIORIDADE = {
    "ok": 0,
    "nao_localizado": 1,
    "sem_texto": 2,
    "formato_nao_suportado": 3,
    "grande_demais": 4,
    "falhou": 5,
}


async def avaliar(pendente: Pendente, baixar: Baixar, ler: Ler, pasta: Path | None) -> Avaliacao:
    """Tenta os Editais da compra até achar o TR; vale o melhor resultado."""
    melhor: Avaliacao | None = None
    for edital in pendente.editais:
        try:
            dados = await baixar(edital.url)  # falha de rede sobe: a compra fica para a próxima
            resultado = await ler(dados)
        except ArquivoGrande:
            resultado = Resultado("grande_demais", "arquivo acima de 50 MB")
        avaliacao = Avaliacao(
            pendente.compra,
            pendente.assinatura,
            edital.sequencial,
            resultado,
            tentativas=pendente.tentativas + 1,
        )
        if resultado.situacao == "ok":
            resultado.tamanho = resultado.tamanho or len(resultado.conteudo)
            if pasta is not None:
                avaliacao.sha256 = gravar_arquivo(pasta, resultado.conteudo, resultado.formato)
            else:  # --validar: não grava
                avaliacao.sha256 = hashlib.sha256(resultado.conteudo).hexdigest()
            resultado.conteudo = b""
            return avaliacao
        if melhor is None or PRIORIDADE[resultado.situacao] < PRIORIDADE[melhor.resultado.situacao]:
            melhor = avaliacao
    assert melhor is not None
    return melhor


async def coletar(
    fila: list[Pendente],
    baixar: Baixar,
    ler: Ler,
    pasta: Path | None,
    minutos: float,
    pausa: float | None = None,
    relogio: Callable[[], float] = time.monotonic,
    concorrencia: int = CONCORRENCIA,
) -> Coleta:
    """Lê a fila até acabar o orçamento; falha de rede isolada fica para a próxima execução.

    Os downloads saem um a cada `pausa` segundos (cortesia com o PNCP); só a leitura, que é CPU,
    corre em paralelo (`concorrencia` subprocessos).
    """
    pausa = PAUSA if pausa is None else pausa
    prazo = relogio() + minutos * 60
    coleta = Coleta(pendentes=len(fila))
    proximos = iter(fila)
    seguidas = 0
    falha_geral: ErroValidacao | None = None
    trava_download = asyncio.Lock()
    liberado_em = 0.0

    async def baixar_com_pausa(url: str) -> bytes:
        nonlocal liberado_em
        async with (
            trava_download
        ):  # um download por vez, `pausa` segundos entre o início de cada um
            espera = liberado_em - time.monotonic()
            if espera > 0:
                await asyncio.sleep(espera)
            liberado_em = time.monotonic() + pausa
        return await baixar(url)

    async def trabalhador() -> None:
        nonlocal seguidas, falha_geral
        while falha_geral is None and relogio() < prazo:
            pendente = next(proximos, None)
            if pendente is None:
                return
            try:
                avaliacao = await avaliar(pendente, baixar_com_pausa, ler, pasta)
            except (httpx.HTTPError, OSError) as exc:
                coleta.falhas_rede[pendente.compra] = f"{type(exc).__name__}: {str(exc)[:150]}"
                seguidas += 1
                if seguidas >= MAX_FALHAS_SEGUIDAS:
                    falha_geral = ErroValidacao(
                        "rede", f"{seguidas} downloads seguidos falharam; o PNCP parece fora do ar"
                    )
                continue
            seguidas = 0
            coleta.avaliadas[pendente.compra] = avaliacao
            log.info("pncp_tr_lida", compra=pendente.compra, situacao=avaliacao.resultado.situacao)
            if avaliacao.sha256:
                coleta.arquivos_novos.add(avaliacao.sha256)

    await asyncio.gather(*(trabalhador() for _ in range(max(concorrencia, 1))))
    if falha_geral is not None:
        raise falha_geral
    tentadas = len(coleta.avaliadas) + len(coleta.falhas_rede)
    if tentadas and len(coleta.falhas_rede) > PISO_FALHAS * tentadas:
        raise ErroValidacao(
            "rede", f"{len(coleta.falhas_rede)} de {tentadas} downloads falharam; nada publicado"
        )
    return coleta


async def publicar(
    conn: psycopg.AsyncConnection, coleta: Coleta, carga_id: UUID, pasta: Path
) -> dict:
    """Grava as linhas numa transação, troca a carga ativa e só então apaga os arquivos órfãos."""
    async with conn.transaction():
        bloqueio = await (
            await conn.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0)) AS ok", (CHAVE_TRAVA,)
            )
        ).fetchone()
        if not bloqueio["ok"]:
            raise ErroValidacao("concorrente", "outra carga de TR está em andamento")
        hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
        await conn.execute(
            "INSERT INTO cargas (id, fonte, data_referencia, status) "
            "VALUES (%s, %s, %s, 'em_andamento')",
            (carga_id, FONTE, hoje),
        )
        async with conn.cursor() as cur:
            for a in coleta.avaliadas.values():
                r = a.resultado
                await cur.execute(
                    "INSERT INTO pncp_tr (compra, edital_assinatura, doc_sequencial, situacao, "
                    "motivo, origem, fim_por, formato, pagina_inicial, pagina_final, "
                    "total_paginas, sha256, bytes, versao, tentativas, extraido_em) "
                    "SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now() "
                    "WHERE EXISTS (SELECT 1 FROM pncp_compras_consultadas WHERE compra = %s) "
                    "ON CONFLICT (compra) DO UPDATE SET "
                    "edital_assinatura = EXCLUDED.edital_assinatura, "
                    "doc_sequencial = EXCLUDED.doc_sequencial, situacao = EXCLUDED.situacao, "
                    "motivo = EXCLUDED.motivo, origem = EXCLUDED.origem, "
                    "fim_por = EXCLUDED.fim_por, formato = EXCLUDED.formato, "
                    "pagina_inicial = EXCLUDED.pagina_inicial, "
                    "pagina_final = EXCLUDED.pagina_final, "
                    "total_paginas = EXCLUDED.total_paginas, sha256 = EXCLUDED.sha256, "
                    "bytes = EXCLUDED.bytes, versao = EXCLUDED.versao, "
                    "tentativas = EXCLUDED.tentativas, extraido_em = now()",
                    (
                        a.compra,
                        a.assinatura,
                        a.doc_sequencial,
                        r.situacao,
                        r.motivo[:300] or None,
                        r.origem or None,
                        r.fim_por or None,
                        r.formato or None,
                        r.pagina_inicial,
                        r.pagina_final,
                        r.total_paginas,
                        a.sha256,
                        r.tamanho or None,
                        VERSAO,
                        a.tentativas,
                        a.compra,
                    ),
                )
        resumo = await (
            await conn.execute(
                "SELECT count(*) FILTER (WHERE situacao = 'ok') AS ok, "
                "count(*) FILTER (WHERE situacao = 'nao_localizado') AS nao_localizado, "
                "count(*) FILTER (WHERE situacao = 'sem_texto') AS sem_texto, "
                "count(*) FILTER (WHERE situacao = 'formato_nao_suportado') AS formato, "
                "count(*) FILTER (WHERE situacao IN ('grande_demais', 'falhou')) AS outras, "
                "count(*) AS avaliadas, coalesce(sum(bytes) FILTER (WHERE situacao = 'ok'), 0) "
                "AS bytes FROM pncp_tr"
            )
        ).fetchone()
        contagens = {
            "pendentes": coleta.pendentes,
            "lidas": len(coleta.avaliadas),
            "falhas_rede": len(coleta.falhas_rede),
            "compras_avaliadas": resumo["avaliadas"],
            "com_tr_separado": resumo["ok"],
            "nao_localizado": resumo["nao_localizado"],
            "sem_texto": resumo["sem_texto"],
            "formato_nao_suportado": resumo["formato"],
            "outras_situacoes": resumo["outras"],
            "bytes_separados": int(resumo["bytes"]),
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
    contagens["arquivos_removidos"] = await remover_orfaos(conn, pasta)
    return contagens


async def remover_orfaos(conn: psycopg.AsyncConnection, pasta: Path) -> int:
    """Apaga os arquivos que nenhuma linha `ok` referencia (e os temporários antigos)."""
    if not pasta.is_dir():
        return 0
    cur = await conn.execute("SELECT DISTINCT sha256 FROM pncp_tr WHERE situacao = 'ok'")
    referenciados = {linha["sha256"] for linha in await cur.fetchall()}
    removidos = 0
    agora = time.time()
    for arquivo in pasta.iterdir():
        if arquivo.name.startswith(".") and arquivo.suffix == ".tmp":
            if agora - arquivo.stat().st_mtime > 3600:
                arquivo.unlink(missing_ok=True)
            continue
        if arquivo.suffix.lstrip(".") in EXTENSAO and arquivo.stem not in referenciados:
            arquivo.unlink(missing_ok=True)
            removidos += 1
    return removidos


def _baixador(client: httpx.AsyncClient) -> Baixar:
    async def baixar(url: str) -> bytes:
        if not url.startswith(PREFIXO_URL):
            raise httpx.InvalidURL("url fora do PNCP")
        ultimo: Exception | None = None
        for _ in range(TENTATIVAS_DOWNLOAD):
            try:
                async with client.stream("GET", url) as resposta:
                    if resposta.status_code >= 500 or resposta.status_code == 429:
                        raise httpx.HTTPStatusError(
                            f"HTTP {resposta.status_code}",
                            request=resposta.request,
                            response=resposta,
                        )
                    resposta.raise_for_status()
                    esperado = resposta.headers.get("content-length")
                    if esperado and int(esperado) > LIMITE_ARQUIVO:
                        raise ArquivoGrande
                    partes: list[bytes] = []
                    total = 0
                    async for parte in resposta.aiter_bytes():
                        total += len(parte)
                        if total > LIMITE_ARQUIVO:
                            raise ArquivoGrande
                        partes.append(parte)
                    return b"".join(partes)
            except ArquivoGrande:
                raise
            except (httpx.HTTPError, ValueError) as exc:
                ultimo = exc
                await asyncio.sleep(1.0)
        assert ultimo is not None
        raise ultimo

    return baixar


async def _ler_isolado(dados: bytes) -> Resultado:
    return await asyncio.to_thread(executar_isolado, dados)


async def carregar(
    conn: psycopg.AsyncConnection,
    baixar: Baixar,
    ler: Ler,
    pasta: Path,
    minutos: float,
    concorrencia: int = CONCORRENCIA,
) -> dict:
    """Lê e publica; qualquer falha fica em `cargas` e deixa os TR anteriores."""
    carga_id = uuid4()
    try:
        fila = await pendentes(conn)
        await conn.commit()  # não segura transação aberta durante a coleta
        coleta = await coletar(fila, baixar, ler, pasta, minutos, concorrencia=concorrencia)
        return await publicar(conn, coleta, carga_id, pasta)
    except Exception as exc:
        await _registrar_falha(conn, carga_id, exc, {}, fonte=FONTE)
        raise


async def principal(argumentos: argparse.Namespace) -> int:
    conn: psycopg.AsyncConnection | None = None
    try:
        settings = get_settings()
        conn = await conectar(settings)
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
            baixar = _baixador(client)
            if argumentos.validar:
                fila = (await pendentes(conn))[:AMOSTRA_VALIDAR]
                coleta = await coletar(fila, baixar, _ler_isolado, None, 10)
                situacoes: dict[str, int] = {}
                for a in coleta.avaliadas.values():
                    situacoes[a.resultado.situacao] = situacoes.get(a.resultado.situacao, 0) + 1
                log.info("pncp_tr_validado", lidas=len(coleta.avaliadas), situacoes=situacoes)
                return 0
            if not await tentar_trava_sessao(conn, CHAVE_TRAVA):
                raise ErroValidacao("concorrente", "outra execução de TR já está rodando")
            contagens = await carregar(
                conn,
                baixar,
                _ler_isolado,
                settings.tr_dir,
                argumentos.minutos,
                argumentos.leitores,
            )
            log.info("pncp_tr_carga", **contagens)
            return 0
    except ErroValidacao as exc:
        log.error("pncp_tr_falha", tipo=exc.tipo, mensagem=str(exc))
        return 1
    except Exception as exc:
        log.error("pncp_tr_falha", tipo=type(exc).__name__, sqlstate=getattr(exc, "sqlstate", None))
        return 1
    finally:
        if conn is not None:
            await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="O TR separado do Edital de cada contratação.")
    parser.add_argument("--validar", action="store_true", help="lê 10 compras, sem gravar")
    parser.add_argument(
        "--minutos",
        type=float,
        default=MINUTOS_PADRAO,
        help=f"orçamento de tempo da coleta (padrão {MINUTOS_PADRAO:g})",
    )
    parser.add_argument(
        "--leitores",
        type=int,
        default=CONCORRENCIA,
        choices=range(1, 5),
        help=f"leituras de PDF em paralelo (padrão {CONCORRENCIA}; o homelab tem 4 CPUs)",
    )
    raise SystemExit(asyncio.run(principal(parser.parse_args())))


if __name__ == "__main__":
    main()
