"""R7.3: documentos das atas do SIGA no site do PRODERJ e a ata gêmea no PNCP (ADR 0049).

- `proderj_arquivos`: os arquivos que a página de cada processo do PRODERJ lista (edital, TR, ETP,
  ata assinada etc.), presos à mesma carga de `proderj_links`. Só endereço, nome e tipo; o arquivo
  continua no site do órgão.
- `v_ata_proderj_arquivos`: por ata do SIGA do PRODERJ, os arquivos do processo que `v_ata_proderj`
  escolhe (mesmo critério), só da carga ativa. É o que o `web_reader` lê.
- `ata_numero_chave(texto)`: `0005/2025/403200-01` e `Ata nº 0005/2025/403200-01/2025` viram
  `5/2025/403200-01`. A mesma regra existe em `pncp_ti.fontes.proderj.chave_da_ata`; os testes
  comparam as duas.
- `v_ata_gemea_pncp`: a ata do SIGA do PRODERJ e a mesma ata publicada no PNCP pelo Estado do RJ
  (CNPJ 42.498.600/0001-71) que já está na base, quando existe.

Revision ID: 0015
Revises: 0014
"""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

CHAVE_RE = "([0-9]{1,6})/([0-9]{4})/([0-9]{6}-[0-9]{2})"
CNPJ_ESTADO_RJ = "42498600000171"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE proderj_arquivos (
            carga_id uuid NOT NULL REFERENCES cargas (id) ON DELETE CASCADE,
            node_id integer NOT NULL,
            sequencia integer NOT NULL,
            tipo text NOT NULL,
            ordem smallint NOT NULL,
            titulo text NOT NULL,
            url text NOT NULL,
            PRIMARY KEY (carga_id, node_id, sequencia),
            CONSTRAINT ck_proderj_arquivo_url CHECK (
                url ~ '^https://www[.]rj[.]gov[.]br/proderj/sites/default/files/[^/]'
                AND url !~ '[?#;\\\\]|%2[eEfF]|%5[cC]|/[.]{1,2}(/|$)|//.*//|/$'
            ),
            CONSTRAINT ck_proderj_arquivo_ordem CHECK (ordem BETWEEN 0 AND 4)
        )
    """)
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON proderj_arquivos TO ingest")
    op.execute("""
        CREATE VIEW v_ata_proderj_arquivos AS
        SELECT b.fonte, b.id_ata, a.sequencia, a.tipo, a.ordem, a.titulo, a.url
        FROM v_busca_atas b
        JOIN LATERAL (
            SELECT pl.carga_id, pl.node_id
            FROM proderj_links pl
            JOIN cargas c ON c.id = pl.carga_id AND c.ativa AND c.fonte = 'proderj'
            WHERE pl.processo IN (SELECT proderj_processo(p) FROM unnest(b.processos) AS p)
            ORDER BY pl.processo
            LIMIT 1
        ) l ON true
        JOIN proderj_arquivos a ON a.carga_id = l.carga_id AND a.node_id = l.node_id
        WHERE b.fonte = 'siga_rj' AND b.unidade_gerenciadora ILIKE 'PRODERJ%'
    """)
    op.execute("GRANT SELECT ON v_ata_proderj_arquivos TO web_reader, ingest")
    op.execute(f"""
        CREATE FUNCTION ata_numero_chave(texto text) RETURNS text
        LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
            SELECT ltrim(m[1], '0') || '/' || m[2] || '/' || m[3]
            FROM (SELECT regexp_match(texto, '{CHAVE_RE}') AS m) x
            WHERE m IS NOT NULL AND ltrim(m[1], '0') <> ''
        $$
    """)
    op.execute(f"""
        CREATE VIEW v_ata_gemea_pncp AS
        SELECT DISTINCT ON (s.id_ata)
               s.fonte, s.id_ata, p.fonte AS gemea_fonte, p.id_ata AS gemea_id
        FROM v_atas_ti_vigentes s
        JOIN v_atas_ti_vigentes p
          ON ata_numero_chave(p.numero) = ata_numero_chave(s.numero)
         AND p.fonte IN ('pncp_busca', 'compras_arp')
         AND p.numero_controle_pncp LIKE '{CNPJ_ESTADO_RJ}-%'
        WHERE s.fonte = 'siga_rj' AND s.unidade_gerenciadora ILIKE 'PRODERJ%'
          AND ata_numero_chave(s.numero) IS NOT NULL
        ORDER BY s.id_ata, p.fonte, p.id_ata
    """)
    op.execute("GRANT SELECT ON v_ata_gemea_pncp TO web_reader, ingest")


def downgrade() -> None:
    op.execute("DROP VIEW v_ata_gemea_pncp")
    op.execute("DROP FUNCTION ata_numero_chave(text)")
    op.execute("DROP VIEW v_ata_proderj_arquivos")
    op.execute("DROP TABLE proderj_arquivos")
