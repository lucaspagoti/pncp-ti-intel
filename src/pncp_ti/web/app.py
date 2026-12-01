"""Aplicação FastAPI da web local (R4, ADR 0018): só leitura, só views, só `127.0.0.1`."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from psycopg_pool import AsyncConnectionPool, PoolTimeout
from starlette.middleware.trustedhost import TrustedHostMiddleware

from pncp_ti.config import get_settings, web_dsn
from pncp_ti.tr_arquivo import caminho_do_arquivo
from pncp_ti.web import consultas, termos
from pncp_ti.web.exportar import CABECALHO_ITENS, gerar_csv

BASE = Path(__file__).parent
HOSTS_PADRAO = "127.0.0.1,localhost,testserver"
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; form-action 'self'; base-uri 'none'; "
    "frame-ancestors 'none'"
)
CABECALHOS_SEGURANCA = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
TIPOS_TR = {
    "pdf": ("application/pdf", "pdf"),
    "docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "docx",
    ),
    "odt": ("application/vnd.oasis.opendocument.text", "odt"),
}
# Descrição de item maior que isso vira resumo com a especificação completa num <details>.
LIMITE_DESCRICAO = 160
# Buscas de exemplo da home: as do aceite da R4 e a da W3.
OPCOES_CONEXAO = "-c default_transaction_read_only=on -c statement_timeout=8000"


def _brl(valor: Decimal | None) -> str:
    if valor is None:
        return "—"
    texto = f"{valor:,.2f}"
    return "R$ " + texto.replace(",", "#").replace(".", ",").replace("#", ".")


def _brl_valor(valor: Decimal | None) -> str:
    """O número sem o "R$", para o cartão destacar a moeda à parte."""
    return _brl(valor).removeprefix("R$ ")


def _data(valor: date | None) -> str:
    return valor.strftime("%d/%m/%Y") if valor else "—"


def _numero(valor: Decimal | None) -> str:
    if valor is None:
        return "—"
    return f"{valor:,.2f}".rstrip("0").rstrip(".").replace(",", ".")


def _url_segura(valor: str | None) -> str:
    """Só http(s) vira link; texto de terceiros nunca vira `javascript:`."""
    return valor if valor and valor.startswith(("https://", "http://")) else ""


def _url_proderj(valor: str | None) -> str:
    """O botão do PRODERJ só aponta para páginas do próprio site do órgão."""
    return valor if valor and valor.startswith("https://www.rj.gov.br/proderj/") else ""


def _url_proderj_arquivo(valor: str | None) -> str:
    """Documento do PRODERJ: só os arquivos publicados no site do órgão (ADR 0049)."""
    ok = valor and valor.startswith("https://www.rj.gov.br/proderj/sites/default/files/")
    return valor if ok else ""


def _url_pncp_arquivo(valor: str | None) -> str:
    """Documento da contratação: só a API de arquivos do PNCP (ADR 0047)."""
    return valor if valor and valor.startswith("https://pncp.gov.br/pncp-api/") else ""


async def conexao(request: Request) -> AsyncIterator[psycopg.AsyncConnection]:
    async with request.app.state.pool.connection() as conn:
        yield conn


Conn = Annotated[psycopg.AsyncConnection, Depends(conexao)]


def criar_app(dsn: str | None = None, tr_dir: Path | None = None) -> FastAPI:
    @asynccontextmanager
    async def ciclo(_: FastAPI) -> AsyncIterator[None]:
        pool = AsyncConnectionPool(
            dsn or web_dsn(get_settings()),
            min_size=1,
            max_size=4,
            # Conexão morta (Postgres reiniciado) é descartada antes de ir para a requisição.
            check=AsyncConnectionPool.check_connection,
            kwargs={"options": OPCOES_CONEXAO, "autocommit": True},
            open=False,
        )
        await pool.open()
        app.state.pool = pool
        try:
            yield
        finally:
            await pool.close()

    app = FastAPI(title="pncp-ti", docs_url=None, redoc_url=None, openapi_url=None, lifespan=ciclo)
    hosts = [h.strip() for h in os.environ.get("WEB_ALLOWED_HOSTS", HOSTS_PADRAO).split(",") if h]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")

    pasta_tr = tr_dir if tr_dir is not None else get_settings().tr_dir
    templates = Jinja2Templates(directory=BASE / "templates")
    templates.env.autoescape = True
    templates.env.filters.update(
        brl=_brl,
        brl_valor=_brl_valor,
        data=_data,
        numero=_numero,
        url_segura=_url_segura,
        url_proderj=_url_proderj,
        url_proderj_arquivo=_url_proderj_arquivo,
        url_pncp_arquivo=_url_pncp_arquivo,
        preco_br=consultas.como_texto,
        dias_restantes=consultas.dias_restantes,
        marcar=termos.marcar,
    )
    templates.env.globals.update(
        FONTES=consultas.FONTES,
        ESFERAS=consultas.ESFERAS,
        ESCOPOS=consultas.ESCOPOS,
        ORDENS=consultas.ROTULOS_ORDEM,
        TAMANHO_PAGINA=consultas.TAMANHO_PAGINA,
        LIMITE_DESCRICAO=LIMITE_DESCRICAO,
    )

    @app.middleware("http")
    async def seguranca(request: Request, call_next):
        resposta = await call_next(request)
        for nome, valor in CABECALHOS_SEGURANCA.items():
            resposta.headers.setdefault(nome, valor)
        return resposta

    def _qs(filtros: consultas.Filtros, **extra: str | int) -> str:
        return urlencode({**filtros.como_dict(), **{k: str(v) for k, v in extra.items()}})

    templates.env.globals["qs"] = _qs

    @app.get("/saude", response_class=PlainTextResponse)
    async def saude(request: Request) -> Response:
        try:
            async with request.app.state.pool.connection(timeout=5) as conn:
                await conn.execute("SELECT 1 FROM v_cargas_web LIMIT 1")
        except (psycopg.Error, PoolTimeout):
            return PlainTextResponse("banco indisponível", status_code=503)
        return PlainTextResponse("ok")

    @app.get("/", response_class=HTMLResponse)
    async def inicio(request: Request, conn: Conn) -> Response:
        # HTMX pede só o conteúdo da casca; a restauração do histórico pede a página inteira.
        parcial = bool(request.headers.get("HX-Request")) and not request.headers.get(
            "HX-History-Restore-Request"
        )
        # Sem nenhum parâmetro preenchido, a primeira visita é a home (ADR 0039). Dentro da
        # casca (HTMX) a lista nunca volta para a home: sem filtro, mostra todas as atas.
        if not parcial and not any(request.query_params.values()):
            home = await consultas.contagens_home(conn)
            contexto = {
                "total": home["total"],
                "categorias": home["categorias"],
                "recortes": home["recortes"],
                "cargas": await consultas.cargas(conn),
            }
            return templates.TemplateResponse(request, "home.html", contexto)
        filtros = consultas.ler_filtros(request.query_params)
        pagina = await consultas.buscar(conn, filtros)
        contexto = {
            "f": filtros,
            "parcial": parcial,
            "p": pagina,
            "janela": consultas.janela_paginas(pagina.pagina, pagina.paginas),
            "opcoes": await consultas.opcoes_filtro(conn),
            "facetas": await consultas.facetas(conn, filtros),
            "ativos": consultas.filtros_ativos(filtros),
            "cargas": await consultas.cargas(conn),
            "alternativas": consultas.alternativas(filtros),
            "sugestoes": (
                await consultas.sugestoes(conn, filtros.q) if filtros.q and not pagina.total else []
            ),
        }
        resposta = templates.TemplateResponse(
            request, "_resultados.html" if parcial else "index.html", contexto
        )
        if parcial and not any(request.query_params.values()):
            # O último filtro saiu: a URL guarda "todas as atas" e não a home.
            resposta.headers["HX-Push-Url"] = "/?explorar=1"
        return resposta

    @app.get("/ata/{fonte}/{id_ata:path}/itens.csv")
    async def exportar_itens(fonte: str, id_ata: str, conn: Conn) -> Response:
        if fonte not in consultas.FONTES or len(id_ata) > 200:
            raise HTTPException(404)
        if await consultas.ata(conn, fonte, id_ata) is None:
            raise HTTPException(404)
        linhas = await consultas.itens(conn, fonte, id_ata, limite=None)
        return Response(
            gerar_csv(linhas, CABECALHO_ITENS),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="itens_ata.csv"'},
        )

    @app.get("/ata/{fonte}/{id_ata:path}/tr")
    async def termo_de_referencia(fonte: str, id_ata: str, conn: Conn) -> Response:
        """O PDF só com o TR, separado do Edital (R7.2, ADR 0048). O caminho vem do hash da view."""
        if fonte not in consultas.FONTES or len(id_ata) > 200:
            raise HTTPException(404)
        tr = await consultas.arquivo_do_tr(conn, fonte, id_ata)
        if tr is None or tr["formato"] not in TIPOS_TR:
            raise HTTPException(404)
        try:
            caminho = caminho_do_arquivo(pasta_tr, tr["sha256"], tr["formato"])
        except ValueError:
            raise HTTPException(404) from None
        if not caminho.is_file():
            raise HTTPException(404)
        tipo, extensao = TIPOS_TR[tr["formato"]]
        return FileResponse(
            caminho,
            media_type=tipo,
            filename=f"TR-{tr['compra']}.{extensao}",
            content_disposition_type="inline" if tr["formato"] == "pdf" else "attachment",
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @app.get("/ata/{fonte}/{id_ata:path}", response_class=HTMLResponse)
    async def detalhe(request: Request, fonte: str, id_ata: str, conn: Conn) -> Response:
        if fonte not in consultas.FONTES or len(id_ata) > 200:
            raise HTTPException(404)
        registro = await consultas.ata(conn, fonte, id_ata)
        if registro is None:
            raise HTTPException(404)
        contexto = {
            "a": registro,
            "itens": await consultas.itens(conn, fonte, id_ata),
            "cargas": await consultas.cargas(conn),
            "proderj": await consultas.link_proderj(conn, fonte, id_ata),
            "documentos": await consultas.documentos(conn, fonte, id_ata),
            "documentos_proderj": await consultas.documentos_proderj(conn, fonte, id_ata),
        }
        return templates.TemplateResponse(request, "ata.html", contexto)

    @app.get("/exportar.csv")
    async def exportar(request: Request, conn: Conn) -> Response:
        filtros = consultas.ler_filtros(request.query_params)
        linhas = await consultas.para_exportar(conn, filtros)
        return Response(
            gerar_csv(linhas),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="atas_ti_vigentes.csv"'},
        )

    return app


def app_padrao() -> FastAPI:
    return criar_app()


def main() -> None:
    import uvicorn

    porta = int(os.environ.get("WEB_PORT", "8000"))
    uvicorn.run(
        "pncp_ti.web.app:app_padrao", factory=True, host="127.0.0.1", port=porta, log_level="info"
    )


if __name__ == "__main__":
    main()
