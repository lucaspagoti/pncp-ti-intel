"""Medição da R7.2: em quantas atas o TR chega a um clique, do órgão ou do Edital (ADR 0048).

Conta por compra e por ata vigente, na mesma base da medição da R7.1 (`pncp_arquivos_auditoria`),
e mostra por que o TR não foi separado quando não foi. Só lê o banco; escreve
`evals/pncp_tr_<data>.md` com contagens, nunca com título ou texto de documento (dado de terceiro).

    python -m pncp_ti.fontes.pncp_tr_auditoria
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from statistics import median, quantiles
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import structlog

from pncp_ti.config import get_settings
from pncp_ti.db import conectar

RAIZ_EVALS = Path(__file__).resolve().parents[3] / "evals"
TR_PROPRIO = ("Termo de Referência", "Projeto Básico")
GRUPOS = (
    ("tr_do_orgao", "TR publicado pelo órgão como arquivo próprio"),
    ("tr_separado", "TR separado do Edital (PDF só com o TR)"),
    ("nao_localizado", "Edital lido, mas o TR não foi localizado nele"),
    ("sem_texto", "Edital escaneado (só imagem; sem OCR)"),
    ("formato", "Edital em formato sem suporte (RAR, DOC antigo, DOCX)"),
    ("outras", "Edital grande demais ou ilegível"),
    ("sem_leitura", "Edital ainda não lido"),
    ("sem_edital", "sem TR nem Edital (só outros documentos ou nenhum)"),
    ("nao_consultada", "compra ainda sem a lista de documentos"),
)

log = structlog.get_logger()

_POR_COMPRA = """
WITH atas AS (
    SELECT pncp_compra(numero_controle_pncp) AS compra, count(*) AS n
    FROM v_atas_ti_vigentes WHERE pncp_compra(numero_controle_pncp) IS NOT NULL GROUP BY 1
)
SELECT a.compra, a.n AS atas, k.ultimo_ok IS NOT NULL AS consultada,
       coalesce(bool_or(d.tipo = ANY(%(proprio)s)), false) AS tr_proprio,
       coalesce(bool_or(d.tipo = 'Edital'), false) AS tem_edital,
       t.situacao, t.origem, t.fim_por, t.formato, t.pagina_inicial, t.pagina_final,
       t.total_paginas, t.bytes
FROM atas a
LEFT JOIN pncp_compras_consultadas k ON k.compra = a.compra
LEFT JOIN pncp_arquivos d ON d.compra = a.compra
LEFT JOIN pncp_tr t ON t.compra = a.compra
GROUP BY a.compra, a.n, k.ultimo_ok, t.situacao, t.origem, t.fim_por, t.formato,
         t.pagina_inicial, t.pagina_final, t.total_paginas, t.bytes
"""


def grupo(linha: dict[str, Any]) -> str:
    if not linha["consultada"]:
        return "nao_consultada"
    if linha["tr_proprio"]:
        return "tr_do_orgao"
    if not linha["tem_edital"]:
        return "sem_edital"
    situacao = linha["situacao"]
    if situacao is None:
        return "sem_leitura"
    if situacao == "ok":
        return "tr_separado"
    if situacao in ("nao_localizado", "sem_texto"):
        return situacao
    return "formato" if situacao == "formato_nao_suportado" else "outras"


def _pct(parte: int, todo: int) -> str:
    return f"{100 * parte / todo:.1f}%".replace(".", ",") if todo else "—"


def _n(valor: int) -> str:
    return f"{valor:,}".replace(",", ".")


def _mb(valor: float) -> str:
    return f"{valor / 1024 / 1024:.1f}".replace(".", ",") + " MB"


def relatorio(linhas: list[dict[str, Any]], hoje: str) -> str:
    compras = len(linhas)
    atas = sum(linha["atas"] for linha in linhas)
    por_grupo = {chave: [x for x in linhas if grupo(x) == chave] for chave, _ in GRUPOS}
    com_tr = por_grupo["tr_do_orgao"] + por_grupo["tr_separado"]
    atas_com_tr = sum(x["atas"] for x in com_tr)
    partes = [
        f"# O TR separado do Edital — {hoje}",
        "",
        "Medição da R7.2 (ADR 0048): em quantas atas de TI vigentes (ARP e busca PNCP) o TR",
        "chega a um clique, como arquivo do órgão ou como PDF separado do Edital. Gerado por",
        "`python -m pncp_ti.fontes.pncp_tr_auditoria` (só lê o banco).",
        "",
        f"- **{_pct(atas_com_tr, atas)} das atas ({_n(atas_com_tr)} de {_n(atas)}) têm o TR a um "
        f"clique** ({_pct(len(com_tr), compras)} das {_n(compras)} compras).",
        "",
        "## Situação das compras",
        "",
        "| Situação | Compras | % das compras | Atas | % das atas |",
        "|---|---:|---:|---:|---:|",
    ]
    for chave, rotulo in GRUPOS:
        g = por_grupo[chave]
        n_atas = sum(x["atas"] for x in g)
        partes.append(
            f"| {rotulo} | {_n(len(g))} | {_pct(len(g), compras)} "
            f"| {_n(n_atas)} | {_pct(n_atas, atas)} |"
        )
    separados = por_grupo["tr_separado"]
    if separados:
        paginas = [
            x["pagina_final"] - x["pagina_inicial"] + 1
            for x in separados
            if x["pagina_inicial"] is not None
        ]
        tamanhos = [x["bytes"] for x in separados if x["bytes"]]
        por_origem: dict[str, int] = {}
        por_fim: dict[str, int] = {}
        for x in separados:
            por_origem[x["origem"]] = por_origem.get(x["origem"], 0) + 1
            por_fim[x["fim_por"] or "—"] = por_fim.get(x["fim_por"] or "—", 0) + 1
        longos = [
            x
            for x in separados
            if x["total_paginas"]
            and x["pagina_final"] - x["pagina_inicial"] + 1 >= 0.8 * x["total_paginas"]
        ]
        decis = quantiles(paginas, n=10) if len(paginas) >= 2 else paginas
        partes += [
            "",
            "## Os TR separados",
            "",
            f"- Tamanho: mediana de {median(paginas):.0f} páginas (90% até {decis[-1]:.0f}); "
            f"{_mb(sum(tamanhos))} no total, {_mb(median(tamanhos))} de mediana.",
            "- Como foi achado: "
            + ", ".join(f"{k} {_n(v)}" for k, v in sorted(por_origem.items()))
            + ".",
            "- Como o fim foi achado: "
            + ", ".join(f"{k} {_n(v)}" for k, v in sorted(por_fim.items()))
            + ". `fim_do_arquivo` é o menos preciso: o recorte pode trazer anexos que vêm depois.",
            f"- Recortes com 80% ou mais das páginas do arquivo: {_n(len(longos))} "
            f"({_pct(len(longos), len(separados))}); vale conferir à mão.",
        ]
    partes += [
        "",
        "## Leitura",
        "",
        'O que sobra em "TR não localizado" é, na maioria, Edital curto que remete o TR a outro',
        "sistema (os pregões federais do Compras.gov.br) ou TR dentro de um arquivo que o órgão",
        "nomeou como Edital sem anexos. Escaneados pedem OCR, e RAR pede um binário externo;",
        "os dois ficam fora desta fase (ADR 0048).",
        "",
    ]
    return "\n".join(partes)


async def principal() -> int:
    conn: psycopg.AsyncConnection | None = None
    try:
        conn = await conectar(get_settings())
        linhas = await (await conn.execute(_POR_COMPRA, {"proprio": list(TR_PROPRIO)})).fetchall()
        hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
        destino = RAIZ_EVALS / f"pncp_tr_{hoje:%Y%m%d}.md"
        destino.write_text(relatorio(linhas, hoje.strftime("%d/%m/%Y")), encoding="utf-8")
        log.info("pncp_tr_auditoria", arquivo=str(destino), compras=len(linhas))
        return 0
    except Exception as exc:
        log.error("pncp_tr_auditoria_falha", tipo=type(exc).__name__)
        return 1
    finally:
        if conn is not None:
            await conn.close()


def main() -> None:
    raise SystemExit(asyncio.run(principal()))


if __name__ == "__main__":
    main()
