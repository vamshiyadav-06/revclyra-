"""ingestion_staged_embeddings: BGE-M3 (dense profile) vectors of staged chunks, saved batch by batch.

A document's profile vectors were built in memory during promotion and written only in the final transaction:
about one chunk a second on a laptop CPU, so a 500-chunk document lost up to 15 minutes of work when the worker
stopped, crashed or was paused near the end. Each batch is now committed here as it finishes; a resumed task
embeds only the staged chunks that have no compatible row yet, and promotion copies the rows into
chunk_embeddings in the same transaction that publishes the chunks. Rows belong to their staged chunk and
disappear with it (ON DELETE CASCADE): discard, cancel, failure and promotion clean them up without new code.
Retrieval never reads this table. Additive; idempotent.

Revision ID: 0030_ingestion_staged_embeddings
Revises: 0029_generated_documents
Create Date: 2026-12-24
"""
from alembic import op
from sqlalchemy import inspect, text

revision = "0030_ingestion_staged_embeddings"
down_revision = "0029_generated_documents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("ingestion_staged_embeddings"):
        return
    bind.execute(text("""
        CREATE TABLE ingestion_staged_embeddings (
            id VARCHAR(36) PRIMARY KEY,
            staged_chunk_id VARCHAR(36) NOT NULL REFERENCES ingestion_staged_chunks(id) ON DELETE CASCADE,
            task_id VARCHAR(36) NOT NULL REFERENCES ingestion_tasks(id) ON DELETE CASCADE,
            embedding_key VARCHAR(100) NOT NULL,
            model_name VARCHAR(255) NOT NULL,
            model_revision VARCHAR(64) NOT NULL,
            embedding_version VARCHAR(64) NOT NULL,
            dimensions INTEGER NOT NULL,
            preprocessing TEXT NOT NULL,
            embedding vector NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT uq_ingestion_staged_embedding UNIQUE (staged_chunk_id, embedding_key),
            CONSTRAINT ck_ingestion_staged_embedding_dimensions CHECK (dimensions IN (384, 1024)),
            CONSTRAINT ck_ingestion_staged_embedding_vector_dimensions CHECK (vector_dims(embedding) = dimensions)
        )
    """))
    bind.execute(text("CREATE INDEX ix_ingestion_staged_embeddings_task_id ON ingestion_staged_embeddings (task_id)"))


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(text("DROP TABLE IF EXISTS ingestion_staged_embeddings"))
