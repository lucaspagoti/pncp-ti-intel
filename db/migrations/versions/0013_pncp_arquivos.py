"""R7.1: documentos da contratação no PNCP — Edital, TR, ETP e demais (ADR 0047).

- `pncp_compra(controle)`: chave da compra (`CNPJ-ANO-SEQ`) a partir do número de controle PNCP
  da ata (`CNPJ-1-SEQCOMPRA/ANO-SEQATA`). A mesma regra está em
  `pncp_ti.fontes.pncp_arquivos.compra_do_controle`; os testes comparam as duas.
- `pncp_compras_consultadas`: estado da consulta de cada compra (quando, se deu certo, quantos
  documentos). É o que torna a carga incremental: a execução seguinte só consulta as novas, as que
  falharam e as consultadas há mais de 30 dias.
- `pncp_arquivos`: metadados de cada documento ativo da compra (tipo, título, data, URL de
  download). Nenhum arquivo é guardado. A URL só pode ser da API de arquivos do PNCP.
- `v_ata_compra` e `v_ata_arquivos`: o que o `web_reader` lê para o bloco "Documentos da
  contratação" no detalhe da ata. `v_cargas_web` não lista `pncp_arquivos`: documento não é dado
  de ata, e o rodapé "Dados de" não recua por causa dele.

Revision ID: 0013
Revises: 0012
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

CONTROLE_RE = "^([0-9]{14})-1-([0-9]{6})/([0-9]{4})-[0-9]{6}$"


def upgrade() -> None:
    op.execute(f"""
        CREATE FUNCTION pncp_compra(controle text) RETURNS text
        LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
            SELECT m[1] || '-' || m[3] || '-' || ltrim(m[2], '0')
            FROM (SELECT regexp_match(btrim(controle), '{CONTROLE_RE}') AS m) x
            WHERE m IS NOT NULL AND ltrim(m[2], '0') <> ''
        $$
    """)
    op.execute("""
        CREATE TABLE pncp_compras_consultadas (
            compra text PRIMARY KEY,
            consultado_em timestamptz NOT NULL,
            status text NOT NULL CHECK (status IN ('ok', 'falhou')),
            arquivos integer NOT NULL DEFAULT 0,
            erro text,
            ultimo_ok timestamptz,
            CONSTRAINT ck_pncp_compra_chave CHECK (compra ~ '^[0-9]{14}-[0-9]{4}-[1-9][0-9]*$')
        )
    """)
    op.execute("""
        CREATE TABLE pncp_arquivos (
            compra text NOT NULL REFERENCES pncp_compras_consultadas (compra) ON DELETE CASCADE,
            sequencial integer NOT NULL,
            tipo_id integer,
            tipo text NOT NULL,
            titulo text NOT NULL,
            url text NOT NULL,
            publicado_em timestamp,
            PRIMARY KEY (compra, sequencial),
            CONSTRAINT ck_pncp_arquivos_url CHECK (url LIKE 'https://pncp.gov.br/pncp-api/%')
        )
    """)
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON pncp_compras_consultadas, pncp_arquivos TO ingest"
    )
    op.execute("""
        CREATE VIEW v_ata_compra AS
        SELECT b.fonte, b.id_ata, k.compra,
               split_part(k.compra, '-', 1) AS cnpj,
               split_part(k.compra, '-', 2)::integer AS ano,
               split_part(k.compra, '-', 3)::integer AS sequencial,
               c.ultimo_ok IS NOT NULL AS consultada,
               coalesce(c.arquivos, 0) AS documentos
        FROM v_busca_atas b
        CROSS JOIN LATERAL (SELECT pncp_compra(b.numero_controle_pncp) AS compra) k
        LEFT JOIN pncp_compras_consultadas c ON c.compra = k.compra
        WHERE k.compra IS NOT NULL
    """)
    # TR (ou o Projeto Básico, que faz o papel dele) e ETP primeiro, depois o Edital (onde o TR
    # costuma estar como anexo) e os demais.
    op.execute("""
        CREATE VIEW v_ata_arquivos AS
        SELECT v.fonte, v.id_ata, a.sequencial, a.tipo, a.titulo, a.url, a.publicado_em,
               CASE a.tipo WHEN 'Termo de Referência' THEN 0
                           WHEN 'Projeto Básico' THEN 0
                           WHEN 'Estudo Técnico Preliminar' THEN 1
                           WHEN 'Edital' THEN 2
                           ELSE 3 END AS ordem
        FROM v_ata_compra v
        JOIN pncp_arquivos a ON a.compra = v.compra
    """)
    op.execute("GRANT SELECT ON v_ata_compra, v_ata_arquivos TO web_reader")
    op.execute("""
        CREATE OR REPLACE VIEW v_cargas_web AS
        SELECT fonte, data_referencia, concluido_em
        FROM cargas
        WHERE ativa AND status = 'concluida' AND fonte NOT IN ('proderj', 'pncp_arquivos')
    """)


def downgrade() -> None:
    op.execute("""
        CREATE OR REPLACE VIEW v_cargas_web AS
        SELECT fonte, data_referencia, concluido_em
        FROM cargas WHERE ativa AND status = 'concluida' AND fonte <> 'proderj'
    """)
    op.execute("DROP VIEW v_ata_arquivos")
    op.execute("DROP VIEW v_ata_compra")
    op.execute("DROP TABLE pncp_arquivos")
    op.execute("DROP TABLE pncp_compras_consultadas")
    op.execute("DROP FUNCTION pncp_compra(text)")
