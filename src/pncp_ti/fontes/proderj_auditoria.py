"""Medição da R7.3: documentos das atas do SIGA RJ (PRODERJ) e ata gêmea no PNCP (ADR 0049).

Conta por ata vigente do SIGA do PRODERJ quantas têm TR, ETP, Edital e ata assinada no site do
órgão e quantas têm a mesma ata no PNCP. Só lê o banco; escreve `evals/proderj_docs_<data>.md`
com contagens, nunca com título de documento (dado de terceiro).

    python -m pncp_ti.fontes.proderj_auditoria
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import structlog

from pncp_ti.config import get_settings
from pncp_ti.db import conectar

RAIZ_EVALS = Path(__file__).resolve().parents[3] / "evals"
log = structlog.get_logger()

_SQL = """
SELECT count(*) AS atas,
       count(*) FILTER (WHERE d.tr IS NOT NULL) AS com_pagina,
       count(*) FILTER (WHERE d.tr) AS com_tr,
       count(*) FILTER (WHERE d.etp) AS com_etp,
       count(*) FILTER (WHERE d.edital) AS com_edital,
       count(*) FILTER (WHERE d.ata) AS com_ata,
       count(*) FILTER (WHERE g.id_ata IS NOT NULL) AS com_gemea
FROM v_atas_ti_vigentes a
LEFT JOIN LATERAL (
    SELECT bool_or(ordem = 0) AS tr, bool_or(ordem = 1) AS etp,
           bool_or(ordem = 2) AS edital, bool_or(ordem = 3) AS ata
    FROM v_ata_proderj_arquivos x WHERE x.fonte = a.fonte AND x.id_ata = a.id_ata
) d ON true
LEFT JOIN v_ata_gemea_pncp g ON g.fonte = a.fonte AND g.id_ata = a.id_ata
WHERE a.fonte = 'siga_rj' AND a.unidade_gerenciadora ILIKE 'PRODERJ%'
"""


def _pct(parte: int, todo: int) -> str:
    return f"{100 * parte / todo:.0f}%" if todo else "—"


def relatorio(c: dict[str, int], hoje: str) -> str:
    n = c["atas"]
    linhas = [
        ("algum documento listado no site do PRODERJ", c["com_pagina"]),
        ("Termo de Referência", c["com_tr"]),
        ("Estudo Técnico Preliminar", c["com_etp"]),
        ("Edital", c["com_edital"]),
        ("Ata de Registro de Preços assinada", c["com_ata"]),
        ("a mesma ata no PNCP (já na base)", c["com_gemea"]),
    ]
    tabela = "\n".join(f"| {rotulo} | {v} | {_pct(v, n)} |" for rotulo, v in linhas)
    return (
        f"# Documentos das atas do PRODERJ — {hoje}\n\n"
        "Medição da R7.3 (ADR 0049) sobre as atas de TI vigentes do SIGA RJ geridas pelo PRODERJ. "
        "Gerado por `python -m pncp_ti.fontes.proderj_auditoria` (só lê o banco).\n\n"
        f"- **{n} atas** vigentes.\n\n"
        "| Documento | Atas | % |\n|---|---:|---:|\n" + tabela + "\n"
    )


async def principal() -> int:
    conn = None
    try:
        conn = await conectar(get_settings())
        contagens = await (await conn.execute(_SQL)).fetchone()
        hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
        destino = RAIZ_EVALS / f"proderj_docs_{hoje:%Y%m%d}.md"
        destino.write_text(relatorio(contagens, hoje.strftime("%d/%m/%Y")), encoding="utf-8")
        log.info("proderj_auditoria", arquivo=str(destino), atas=contagens["atas"])
        return 0
    except Exception as exc:
        log.error("proderj_auditoria_falha", tipo=type(exc).__name__)
        return 1
    finally:
        if conn is not None:
            await conn.close()


def main() -> None:
    raise SystemExit(asyncio.run(principal()))


if __name__ == "__main__":
    main()
