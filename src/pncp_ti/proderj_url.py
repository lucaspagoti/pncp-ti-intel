"""Endereço de arquivo do site do PRODERJ (ADR 0049): único ponto que decide se a URL vale.

Sem dependências, para a carga (`fontes/proderj.py`) e a web usarem a mesma regra. O prefixo sozinho
não basta: `%2e%2e/` ou `..` fazem o servidor resolver para fora da pasta de arquivos.
"""

from __future__ import annotations

import re

RAIZ_ARQUIVOS = "https://www.rj.gov.br/proderj/sites/default/files/"
# Depois da raiz só caracteres comuns de nome de arquivo; `%` só como `%HH`, sem os que mudam o
# caminho (`.`, `/`, `\`) e sem `?`, `#`, `;` nem barra invertida. A mesma regra está no `CHECK`
# `ck_proderj_arquivo_url` da migração 0015.
_RESTO = re.compile(r"^(?:[A-Za-z0-9._~!$&'()*+,=:@/-]|%(?!2[eEfF]|5[cC])[0-9A-Fa-f]{2})+$")


def url_de_arquivo_valida(url: str | None) -> bool:
    if not url or not url.startswith(RAIZ_ARQUIVOS):
        return False
    resto = url[len(RAIZ_ARQUIVOS) :]
    if not _RESTO.match(resto):
        return False
    segmentos = resto.split("/")
    return all(s not in ("", ".", "..") for s in segmentos)
