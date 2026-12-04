"""Project saved source chunks into searchable rows and store derived vectors."""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE document_chunks (
            row_id INTEGER PRIMARY KEY,
            id TEXT NOT NULL UNIQUE,
            document_id TEXT NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
            chunk_index INTEGER NOT NULL,
            source_chunk_id TEXT NOT NULL,
            content TEXT NOT NULL,
            location TEXT NOT NULL,
            revision INTEGER NOT NULL,
            UNIQUE (document_id, chunk_index)
        )
    """)
    op.execute("""
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            content, content='document_chunks', content_rowid='row_id',
            tokenize='trigram'
        )
    """)
    op.execute("""
        CREATE TABLE chunk_vectors (
            chunk_id TEXT NOT NULL PRIMARY KEY REFERENCES document_chunks(id) ON DELETE CASCADE,
            revision INTEGER NOT NULL,
            privacy_epoch INTEGER NOT NULL,
            dim INTEGER NOT NULL CHECK (dim = 512),
            embedding BLOB NOT NULL CHECK (length(embedding) = dim * 4)
        )
    """)
    op.execute("""
        CREATE TABLE memory_vectors (
            memory_id TEXT NOT NULL PRIMARY KEY REFERENCES resources(id) ON DELETE CASCADE,
            revision INTEGER NOT NULL,
            privacy_epoch INTEGER NOT NULL,
            dim INTEGER NOT NULL CHECK (dim = 512),
            embedding BLOB NOT NULL CHECK (length(embedding) = dim * 4)
        )
    """)
    op.execute("""
        CREATE TRIGGER document_chunks_insert AFTER INSERT ON document_chunks
        BEGIN
            INSERT INTO chunks_fts(rowid, content) VALUES (NEW.row_id, NEW.content);
        END
    """)
    op.execute("""
        CREATE TRIGGER document_chunks_delete AFTER DELETE ON document_chunks
        BEGIN
            INSERT INTO chunks_fts(chunks_fts, rowid, content)
            VALUES ('delete', OLD.row_id, OLD.content);
            DELETE FROM chunk_vectors WHERE chunk_id = OLD.id;
        END
    """)
    # This statement is shared by backfill and both write triggers. Keep the
    # original chunk labels and order so saved source citations still resolve.
    project_chunks = """
        INSERT INTO document_chunks
            (id, document_id, chunk_index, source_chunk_id, content, location, revision)
        SELECT {resource}.id || ':' || json_extract(j.value, '$.id'),
               {resource}.id, j.key, json_extract(j.value, '$.id'),
               json_extract(j.value, '$.text'), json_extract(j.value, '$.location'),
               {resource}.revision
        FROM {source} json_each({resource}.data, '$.chunks') AS j
        WHERE {resource}.kind = 'knowledge_source'
    """
    op.execute(project_chunks.format(resource="r", source="resources AS r CROSS JOIN"))
    insert_new = project_chunks.format(resource="NEW", source="")
    op.execute(f"""
        CREATE TRIGGER knowledge_source_insert AFTER INSERT ON resources
        WHEN NEW.kind = 'knowledge_source'
        BEGIN
            {insert_new};
        END
    """)
    op.execute(f"""
        CREATE TRIGGER search_resource_update AFTER UPDATE OF data, revision ON resources
        WHEN OLD.kind IN ('knowledge_source', 'assistant_memory')
        BEGIN
            DELETE FROM document_chunks WHERE document_id = OLD.id;
            DELETE FROM memory_vectors WHERE memory_id = OLD.id;
            {insert_new};
        END
    """)
    op.execute("""
        CREATE TRIGGER search_resource_delete BEFORE DELETE ON resources
        WHEN OLD.kind IN ('knowledge_source', 'assistant_memory')
        BEGIN
            DELETE FROM document_chunks WHERE document_id = OLD.id;
            DELETE FROM memory_vectors WHERE memory_id = OLD.id;
        END
    """)


def downgrade():
    for trigger in (
        "search_resource_delete",
        "search_resource_update",
        "knowledge_source_insert",
        "document_chunks_delete",
        "document_chunks_insert",
    ):
        op.execute(f"DROP TRIGGER {trigger}")
    for table in ("memory_vectors", "chunk_vectors", "chunks_fts", "document_chunks"):
        op.drop_table(table)
