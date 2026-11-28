"""Medição da R7.1: quantas atas chegam ao TR e ao ETP pelos documentos do PNCP (ADR 0047).

Responde à pergunta que decide a R7.2: em quantas compras o TR é um arquivo próprio e em quantas
ele só pode estar dentro do Edital (e, portanto, só se acha baixando e abrindo o arquivo). Conta por
compra e por ata vigente, porque uma compra com muitas atas pesa mais para quem usa a busca.

Só lê o banco; escreve `evals/pncp_arquivos_<data>.md`. Mostra só contagens e tipos de documento,
nunca títulos (texto de terceiros).

    python -m pncp_ti.fontes.pncp_arquivos_auditoria
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import structlog

from pncp_ti.config import get_settings
from pncp_ti.db import conectar

RAIZ_EVALS = Path(__file__).resolve().parents[3] / "evals"
TR, ETP, EDITAL = "Termo de Referência", "Estudo Técnico Preliminar", "Edital"
GRUPOS = (
    ("tr", "TR como arquivo próprio"),
    ("so_edital", "sem TR próprio, com Edital (o TR deve estar dentro dele)"),
    ("sem_edital", "sem TR nem Edital (só outros documentos)"),
    ("vazia", "nenhum documento publicado"),
    ("pendente", "ainda não consultada"),
)

log = structlog.get_logger()

_POR_COMPRA = """
WITH compras AS (
    SELECT DISTINCT pncp_compra(numero_controle_pncp) AS compra
    FROM v_atas_ti_vigentes WHERE pncp_compra(numero_controle_pncp) IS NOT NULL
), atas AS (
    SELECT pncp_compra(numero_controle_pncp) AS compra, count(*) AS n
    FROM v_atas_ti_vigentes WHERE pncp_compra(numero_controle_pncp) IS NOT NULL GROUP BY 1
)
SELECT c.compra, a.n AS atas, k.ultimo_ok IS NOT NULL AS consultada,
       coalesce(bool_or(d.tipo = %(tr)s), false) AS tem_tr,
       coalesce(bool_or(d.tipo = %(etp)s), false) AS tem_etp,
       coalesce(bool_or(d.tipo = %(edital)s), false) AS tem_edital,
       coalesce(bool_or(d.tipo = %(edital)s AND lower(d.titulo) LIKE '%%.zip'), false)
           AS edital_zip,
       count(d.sequencial) AS documentos
FROM compras c
JOIN atas a USING (compra)
LEFT JOIN pncp_compras_consultadas k USING (compra)
LEFT JOIN pncp_arquivos d USING (compra)
GROUP BY c.compra, a.n, k.ultimo_ok
"""

_TIPOS = """
SELECT d.tipo, count(DISTINCT d.compra) AS compras
FROM pncp_arquivos d
WHERE d.compra IN (
    SELECT pncp_compra(numero_controle_pncp) FROM v_atas_ti_vigentes
)
GROUP BY 1 ORDER BY 2 DESC, 1
"""


def grupo(linha: dict[str, Any]) -> str:
    if not linha["consultada"]:
        return "pendente"
    if linha["tem_tr"]:
        return "tr"
    if linha["tem_edital"]:
        return "so_edital"
    return "sem_edital" if linha["documentos"] else "vazia"


def _pct(parte: int, todo: int) -> str:
    return f"{100 * parte / todo:.1f}%".replace(".", ",") if todo else "—"


def _n(valor: int) -> str:
    return f"{valor:,}".replace(",", ".")


def relatorio(linhas: list[dict[str, Any]], tipos: list[dict[str, Any]], hoje: str) -> str:
    compras = len(linhas)
    atas = sum(linha["atas"] for linha in linhas)
    consultadas = [linha for linha in linhas if linha["consultada"]]
    por_grupo = {chave: [linha for linha in linhas if grupo(linha) == chave] for chave, _ in GRUPOS}
    partes = [
        f"# Documentos das contratações no PNCP — {hoje}",
        "",
        "Medição da R7.1 (ADR 0047): em quantas compras das atas de TI vigentes (ARP e busca",
        "PNCP) o Termo de Referência é um arquivo próprio no PNCP e em quantas ele só pode estar",
        "dentro do Edital. Gerado por `python -m pncp_ti.fontes.pncp_arquivos_auditoria`",
        "(só lê o banco).",
        "",
        f"- Compras: **{_n(compras)}** ({_n(len(consultadas))} consultadas, "
        f"{_pct(len(consultadas), compras)}), de **{_n(atas)}** atas vigentes.",
        "",
        "## Onde está o TR",
        "",
        "| Situação | Compras | % das compras | Atas | % das atas |",
        "|---|---:|---:|---:|---:|",
    ]
    for chave, rotulo in GRUPOS:
        grupo_linhas = por_grupo[chave]
        n_atas = sum(linha["atas"] for linha in grupo_linhas)
        partes.append(
            f"| {rotulo} | {_n(len(grupo_linhas))} | {_pct(len(grupo_linhas), compras)} "
            f"| {_n(n_atas)} | {_pct(n_atas, atas)} |"
        )
    com_etp = [linha for linha in consultadas if linha["tem_etp"]]
    so_edital = por_grupo["so_edital"]
    zip_ = [linha for linha in so_edital if linha["edital_zip"]]
    partes += [
        "",
        f"- ETP como arquivo próprio: {_n(len(com_etp))} compras "
        f"({_pct(len(com_etp), len(consultadas))} das consultadas).",
        f"- Das compras só com Edital, {_n(len(zip_))} ({_pct(len(zip_), len(so_edital))}) têm um "
        "Edital cujo título termina em `.zip` (piso: o título nem sempre traz a extensão).",
        "",
        "## Tipos de documento",
        "",
        "Compras consultadas com ao menos um documento de cada tipo.",
        "",
        "| Tipo | Compras | % das consultadas |",
        "|---|---:|---:|",
    ]
    partes += [
        f"| {t['tipo']} | {_n(t['compras'])} | {_pct(t['compras'], len(consultadas))} |"
        for t in tipos
    ]
    partes += [
        "",
        "## Leitura",
        "",
        "A R7.1 entrega o TR a um clique nas compras da primeira linha. Nas da segunda, o TR só",
        "se acha abrindo o Edital: é o tamanho do ganho possível da R7.2 (baixar, abrir ZIP e",
        "extrair o texto).",
        "",
    ]
    return "\n".join(partes)


async def principal() -> int:
    conn: psycopg.AsyncConnection | None = None
    try:
        conn = await conectar(get_settings())
        parametros = {"tr": TR, "etp": ETP, "edital": EDITAL}
        linhas = await (await conn.execute(_POR_COMPRA, parametros)).fetchall()
        tipos = await (await conn.execute(_TIPOS)).fetchall()
        hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
        destino = RAIZ_EVALS / f"pncp_arquivos_{hoje:%Y%m%d}.md"
        destino.write_text(relatorio(linhas, tipos, hoje.strftime("%d/%m/%Y")), encoding="utf-8")
        log.info("pncp_arquivos_auditoria", arquivo=str(destino), compras=len(linhas))
        return 0
    except Exception as exc:
        log.error("pncp_arquivos_auditoria_falha", tipo=type(exc).__name__)
        return 1
    finally:
        if conn is not None:
            await conn.close()


def main() -> None:
    raise SystemExit(asyncio.run(principal()))


if __name__ == "__main__":
    main()
