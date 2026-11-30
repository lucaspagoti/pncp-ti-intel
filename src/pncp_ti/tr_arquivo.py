"""Onde ficam os PDFs do TR separado do Edital (R7.2, ADR 0048).

Módulo mínimo e sem dependências, usado pela carga (que grava) e pela web (que serve). O nome do
arquivo é o sha256 do conteúdo; o caminho nunca é montado com texto vindo de requisição.
"""

from __future__ import annotations

import re
from pathlib import Path

EXTENSAO = {"pdf": "pdf", "docx": "docx", "odt": "odt"}
_SHA = re.compile(r"^[0-9a-f]{64}$")


def caminho_do_arquivo(pasta: Path, sha256: str, formato: str) -> Path:
    if not _SHA.fullmatch(sha256) or formato not in EXTENSAO:
        raise ValueError("hash ou formato inválido")
    return pasta / f"{sha256}.{EXTENSAO[formato]}"
