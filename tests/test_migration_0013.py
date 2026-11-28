"""Migração 0013 (ADR 0047): sobe sobre dados da 0012, desce de volta e sobe de novo (QA-R7-002)."""

import os
import subprocess
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from pncp_ti.config import admin_dsn, get_settings, web_dsn

REPO_ROOT = Path(__file__).parent.parent
OBJETOS = ("pncp_compras_consultadas", "pncp_arquivos", "v_ata_compra", "v_ata_arquivos")


def _alembic(env, *args):
    subprocess.run(["uv", "run", "alembic", *args], check=True, env=env, cwd=REPO_ROOT)


@pytest.fixture
def banco_na_0012():
    settings = get_settings()
    nome = f"pncp_mig13_{uuid4().hex}"
    dsn_admin = admin_dsn(replace(settings, postgres_db="postgres"))
    with psycopg.connect(dsn_admin, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(nome)))
    env = {**os.environ, "POSTGRES_DB": nome}
    try:
        _alembic(env, "upgrade", "0012")
        yield env, nome
    finally:
        with psycopg.connect(dsn_admin, autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(nome))
            )


def _existentes(conn) -> set[str]:
    return {
        nome
        for nome in OBJETOS
        if conn.execute("SELECT to_regclass(%s)", (nome,)).fetchone()[0] is not None
    }


def _web_cargas(nome: str) -> list[str]:
    dsn = web_dsn(replace(get_settings(), postgres_db=nome))
    with psycopg.connect(dsn) as conn:
        return sorted(f for (f,) in conn.execute("SELECT fonte FROM v_cargas_web"))


def test_0013_sobe_desce_e_sobe_de_novo(banco_na_0012):
    env, nome = banco_na_0012
    configuracao = replace(get_settings(), postgres_db=nome)
    with psycopg.connect(admin_dsn(configuracao)) as conn:
        for fonte in ("compras_arp", "proderj"):
            conn.execute(
                "INSERT INTO cargas (id, fonte, data_referencia, status, ativa) "
                "VALUES (%s, %s, current_date, 'concluida', true)",
                (uuid4(), fonte),
            )
        carga = conn.execute("SELECT id FROM cargas WHERE fonte = 'compras_arp'").fetchone()[0]
        conn.execute(
            "INSERT INTO atas (carga_id, id_origem, numero, objeto, status_origem, is_ti, "
            "vigente_na_origem, fim, numero_controle_pncp) VALUES (%s, 'A1', '1', 'Notebooks', "
            "'Ativa', true, true, %s, '18715532000170-1-000175/2024-000001')",
            (carga, date.today() + timedelta(days=30)),
        )
        conn.execute("SELECT atualizar_busca()")

    _alembic(env, "upgrade", "0013")
    with psycopg.connect(admin_dsn(configuracao)) as conn:
        assert _existentes(conn) == set(OBJETOS)
        assert conn.execute(
            "SELECT compra, consultada, documentos FROM v_ata_compra"
        ).fetchall() == [("18715532000170-2024-175", False, 0)]
        conn.execute(
            "INSERT INTO cargas (id, fonte, data_referencia, status, ativa) "
            "VALUES (%s, 'pncp_arquivos', current_date, 'concluida', true)",
            (uuid4(),),
        )
    assert _web_cargas(nome) == ["compras_arp"]

    _alembic(env, "downgrade", "0012")
    with psycopg.connect(admin_dsn(configuracao)) as conn:
        assert _existentes(conn) == set()
        assert conn.execute("SELECT to_regprocedure('pncp_compra(text)')").fetchone() == (None,)
        # A 0012 volta a esconder só o PRODERJ do rodapé; o resto do banco fica como estava.
        assert conn.execute("SELECT id_ata FROM v_busca_atas").fetchall() == [("A1",)]
    assert _web_cargas(nome) == ["compras_arp", "pncp_arquivos"]

    _alembic(env, "upgrade", "head")
    with psycopg.connect(admin_dsn(configuracao)) as conn:
        assert _existentes(conn) == set(OBJETOS)
    assert _web_cargas(nome) == ["compras_arp"]
