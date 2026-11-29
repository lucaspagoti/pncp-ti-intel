"""R7.2: o TR separado do Edital — metadados do PDF recortado (ADR 0048).

- `pncp_tr`: uma linha por compra avaliada. Guarda o resultado da leitura do Edital (`situacao`),
  como o TR foi achado e o hash do arquivo recortado. O PDF fica em disco
  (`data/tr/<sha256>.<ext>`), fora do banco e do backup: é derivado do PNCP e a carga o
  refaz. A linha cai com a compra
  (`ON DELETE CASCADE` de `pncp_compras_consultadas`, que a R7.1 poda quando a ata vence).
- `edital_assinatura`: hash dos Editais da compra no PNCP (sequencial e data). Quando o órgão
  publica uma retificação, a assinatura muda e a compra é relida.
- `v_ata_tr`: só o que o `web_reader` precisa para oferecer o PDF da ata; só linhas `ok`, só de
  compras sem TR próprio (a web mostra o arquivo do órgão, quando ele existe).
- `v_cargas_web` não lista `pncp_tr`.

Revision ID: 0014
Revises: 0013
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE pncp_tr (
            compra text PRIMARY KEY
                REFERENCES pncp_compras_consultadas (compra) ON DELETE CASCADE,
            edital_assinatura text NOT NULL,
            doc_sequencial integer,
            situacao text NOT NULL CHECK (situacao IN (
                'ok', 'nao_localizado', 'sem_texto', 'formato_nao_suportado',
                'grande_demais', 'falhou')),
            motivo text,
            origem text,
            fim_por text,
            formato text,
            pagina_inicial integer,
            pagina_final integer,
            total_paginas integer,
            sha256 text,
            bytes integer,
            versao integer NOT NULL,
            tentativas integer NOT NULL DEFAULT 1,
            extraido_em timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_pncp_tr_ok CHECK (
                situacao <> 'ok' OR (
                    sha256 ~ '^[0-9a-f]{64}$' AND bytes > 0
                    AND formato IN ('pdf', 'docx', 'odt')
                    AND origem IN ('paginas_do_pdf', 'marcador_do_pdf', 'membro_zip'))),
            CONSTRAINT ck_pncp_tr_paginas CHECK (
                pagina_inicial IS NULL OR (
                    pagina_inicial >= 1 AND pagina_final >= pagina_inicial
                    AND total_paginas >= pagina_final))
        )
    """)
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON pncp_tr TO ingest")
    op.execute("""
        CREATE VIEW v_ata_tr AS
        SELECT v.fonte, v.id_ata, v.compra, t.formato, t.sha256, t.bytes, t.origem, t.fim_por,
               t.pagina_inicial, t.pagina_final, t.total_paginas, t.doc_sequencial
        FROM v_ata_compra v
        JOIN pncp_tr t ON t.compra = v.compra AND t.situacao = 'ok'
        WHERE NOT EXISTS (
            SELECT 1 FROM pncp_arquivos a
            WHERE a.compra = v.compra AND a.tipo IN ('Termo de Referência', 'Projeto Básico'))
    """)
    op.execute("GRANT SELECT ON v_ata_tr TO web_reader")
    op.execute("""
        CREATE OR REPLACE VIEW v_cargas_web AS
        SELECT fonte, data_referencia, concluido_em
        FROM cargas
        WHERE ativa AND status = 'concluida'
          AND fonte NOT IN ('proderj', 'pncp_arquivos', 'pncp_tr')
    """)


def downgrade() -> None:
    op.execute("""
        CREATE OR REPLACE VIEW v_cargas_web AS
        SELECT fonte, data_referencia, concluido_em
        FROM cargas
        WHERE ativa AND status = 'concluida' AND fonte NOT IN ('proderj', 'pncp_arquivos')
    """)
    op.execute("DROP VIEW v_ata_tr")
    op.execute("DROP TABLE pncp_tr")
