"""Scoped full-text lookup and derived vector rows in the business SQLite database."""

import json
import re
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import text

from app.knowledge_folders import SUBTREE


@dataclass(frozen=True)
class VectorInput:
    kind: str
    ident: str
    owner: str
    revision: int
    epoch: int
    content: str


OWNER_SETTINGS = """
    LEFT JOIN resources AS settings ON settings.owner_id = r.owner_id
        AND settings.kind = 'memory_settings'
    JOIN resources AS integration ON integration.owner_id = r.owner_id
        AND integration.kind = 'integration_settings'
        AND json_extract(integration.data, '$.semantic_enabled') = 1
"""
EPOCH = "coalesce(json_extract(settings.data, '$.privacy_epoch'), 0)"
ACTIVE_MEMORY = """
    r.kind = 'assistant_memory'
    AND json_extract(r.data, '$.status') = 'active'
    AND coalesce(json_extract(settings.data, '$.recall_enabled'), 1) = 1
    AND (json_extract(r.data, '$.expires_at') IS NULL
         OR julianday(json_extract(r.data, '$.expires_at')) > julianday('now'))
"""


def schedule(db):
    index = db.info.get("semantic_index")
    if index is not None:
        # The worker acquires BEGIN IMMEDIATE before selecting work, so it can
        # only observe this write after its transaction commits or rolls back.
        index.schedule()


async def update_document_organization(db, source, folder_id, tags):
    if source.folder_id == folder_id and source.data.get("tags", []) == tags:
        return

    # Advancing the resource revision rebuilds its FTS rows and deletes the
    # embeddings. Folder/tag edits leave the indexed text unchanged.
    vectors = (await db.execute(
        text(f"""
            SELECT v.chunk_id, v.privacy_epoch, v.dim, v.embedding
            FROM chunk_vectors AS v
            JOIN document_chunks AS c ON c.id = v.chunk_id AND c.revision = v.revision
            JOIN resources AS r ON r.id = c.document_id AND r.revision = c.revision
            {OWNER_SETTINGS}
            WHERE r.id = :id AND r.owner_id = :owner AND v.privacy_epoch = {EPOCH}
        """),
        {"id": source.id, "owner": source.owner_id},
    )).mappings().all()
    source.folder_id = folder_id
    if source.data.get("tags", []) != tags:
        source.data = {**source.data, "tags": tags}
    source.revision += 1
    await db.flush()
    if vectors:
        await db.execute(
            text("""
                INSERT INTO chunk_vectors (chunk_id, revision, privacy_epoch, dim, embedding)
                VALUES (:chunk_id, :revision, :privacy_epoch, :dim, :embedding)
            """),
            [dict(row, revision=source.revision) for row in vectors],
        )
    schedule(db)


async def invalidate_owner(db, owner):
    await db.execute(
        text("""
            DELETE FROM chunk_vectors WHERE chunk_id IN (
                SELECT c.id FROM document_chunks AS c
                JOIN resources AS r ON r.id = c.document_id
                WHERE r.owner_id = :owner
            )
        """),
        {"owner": owner},
    )
    await db.execute(
        text("""
            DELETE FROM memory_vectors WHERE memory_id IN (
                SELECT id FROM resources
                WHERE owner_id = :owner AND kind = 'assistant_memory'
            )
        """),
        {"owner": owner},
    )
    schedule(db)


async def pending_vectors(db, *, chunk_ids=None, memory_ids=None, limit=24):
    """Select missing vectors from the current, eligible source rows."""
    results = []
    if chunk_ids != []:
        rows = await db.execute(
            text(f"""
                SELECT c.id, r.owner_id, c.revision, {EPOCH}, c.content
                FROM document_chunks AS c
                JOIN resources AS r ON r.id = c.document_id AND r.revision = c.revision
                {OWNER_SETTINGS}
                LEFT JOIN chunk_vectors AS v ON v.chunk_id = c.id
                    AND v.revision = c.revision AND v.privacy_epoch = {EPOCH}
                WHERE r.kind = 'knowledge_source' AND v.chunk_id IS NULL
                  AND (:ids IS NULL OR c.id IN (SELECT value FROM json_each(:ids)))
                ORDER BY c.row_id LIMIT :limit
            """),
            {
                "ids": None if chunk_ids is None else json.dumps(chunk_ids),
                "limit": limit,
            },
        )
        results.extend(VectorInput("document", *row) for row in rows)
    if memory_ids != []:
        rows = await db.execute(
            text(f"""
                SELECT r.id, r.owner_id, r.revision, {EPOCH},
                    trim(json_extract(r.data, '$.key') || char(10) || json_extract(r.data, '$.content'))
                FROM resources AS r
                {OWNER_SETTINGS}
                LEFT JOIN memory_vectors AS v ON v.memory_id = r.id
                    AND v.revision = r.revision AND v.privacy_epoch = {EPOCH}
                WHERE {ACTIVE_MEMORY} AND v.memory_id IS NULL
                  AND (:ids IS NULL OR r.id IN (SELECT value FROM json_each(:ids)))
                ORDER BY r.id LIMIT :limit
            """),
            {
                "ids": None if memory_ids is None else json.dumps(memory_ids),
                "limit": limit,
            },
        )
        results.extend(VectorInput("memory", *row) for row in rows)
    return results


async def save_vectors(db, inputs, blobs):
    """Persist only embeddings that still match the owner, text and version."""
    if not inputs:
        return
    current = set(
        await pending_vectors(
            db,
            chunk_ids=[i.ident for i in inputs if i.kind == "document"],
            memory_ids=[i.ident for i in inputs if i.kind == "memory"],
            limit=len(inputs),
        )
    )
    values = defaultdict(list)
    for item, blob in zip(inputs, blobs, strict=True):
        if item in current:
            values[item.kind].append(
                {
                    "id": item.ident,
                    "revision": item.revision,
                    "epoch": item.epoch,
                    "embedding": blob,
                }
            )
    for kind, table, key in (
        ("document", "chunk_vectors", "chunk_id"),
        ("memory", "memory_vectors", "memory_id"),
    ):
        if values[kind]:
            await db.execute(
                text(f"""
                    INSERT INTO {table} ({key}, revision, privacy_epoch, dim, embedding)
                    VALUES (:id, :revision, :epoch, 512, :embedding)
                    ON CONFLICT ({key}) DO UPDATE SET revision = excluded.revision,
                        privacy_epoch = excluded.privacy_epoch, embedding = excluded.embedding
                """),
                values[kind],
            )


async def memory_vectors(db, owner, epoch, records):
    rows = await db.execute(
        text("""
            SELECT r.id, r.revision, v.embedding FROM resources AS r
            JOIN memory_vectors AS v ON v.memory_id = r.id AND v.revision = r.revision
            WHERE r.owner_id = :owner AND r.kind = 'assistant_memory'
              AND v.privacy_epoch = :epoch AND r.id IN (SELECT value FROM json_each(:ids))
        """),
        {"owner": owner, "epoch": epoch, "ids": json.dumps(records)},
    )
    vectors = rows.all()
    return vectors if len(vectors) == len(records) else []


def scope_parameters(owner, source_ids, course_id, unclassified, folder_id=None):
    return {
        "owner": owner,
        "source_ids": None if source_ids is None else json.dumps(source_ids),
        "course": course_id,
        "folder": folder_id,
        "unclassified": unclassified,
    }


SCOPE = f"""
    r.owner_id = :owner AND r.kind = 'knowledge_source'
    AND (:source_ids IS NULL OR r.id IN (SELECT value FROM json_each(:source_ids)))
    AND (:course IS NULL OR json_extract(r.data, '$.course_id') = :course)
    AND (:folder IS NULL OR r.folder_id IN ({SUBTREE}))
    AND (NOT :unclassified OR coalesce(json_extract(r.data, '$.course_id'), '') = '')
    AND c.revision = r.revision
"""

HIT_COLUMNS = """
    c.id, c.revision, c.document_id AS source_id, c.source_chunk_id AS chunk_id,
    json_extract(r.data, '$.title') AS title, json_extract(r.data, '$.filename') AS filename,
    c.location, c.content AS text, json_extract(r.data, '$.url') AS url, r.folder_id
"""


async def keyword_hits(db, query, scope, limit):
    tokens = dict.fromkeys(re.findall(r"[\w]+", query.casefold()))
    # MATCH receives quoted terms as a bound string, including user input that
    # contains quotes, operators or punctuation. Trigram needs three characters.
    terms = " OR ".join(f'"{term}"' for term in tokens if len(term) >= 3)
    hits = []
    if terms:
        rows = await db.execute(
            text(f"""
                SELECT {HIT_COLUMNS} FROM chunks_fts
                JOIN document_chunks AS c ON c.row_id = chunks_fts.rowid
                JOIN resources AS r ON r.id = c.document_id
                WHERE chunks_fts MATCH :terms AND {SCOPE}
                ORDER BY bm25(chunks_fts), c.id LIMIT :limit
            """),
            {**scope, "terms": terms, "limit": limit},
        )
        hits.extend(rows.mappings().all())

    # A one-/two-character query has no trigrams. Also retain the existing
    # partial-match behavior when a longer Chinese phrase yields few hits.
    legacy = re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", query.casefold())[:200]
    if len(hits) < limit and legacy:
        rows = await db.execute(
            text(f"""
                SELECT {HIT_COLUMNS}, (
                    SELECT count(*) FROM json_each(:terms)
                    WHERE instr(lower(c.content), value) > 0
                ) AS matches
                FROM document_chunks AS c JOIN resources AS r ON r.id = c.document_id
                WHERE {SCOPE} AND matches > 0
                  AND c.id NOT IN (SELECT value FROM json_each(:existing))
                ORDER BY matches DESC, c.id LIMIT :limit
            """),
            {
                **scope,
                "terms": json.dumps(legacy),
                "existing": json.dumps([hit["id"] for hit in hits]),
                "limit": limit - len(hits),
            },
        )
        hits.extend(rows.mappings().all())
    return hits


async def document_vectors(db, scope, epoch):
    rows = (
        await db.execute(
            text(f"""
            SELECT c.id, c.revision, v.embedding
            FROM document_chunks AS c JOIN resources AS r ON r.id = c.document_id
            LEFT JOIN chunk_vectors AS v ON v.chunk_id = c.id
                AND v.revision = c.revision AND v.privacy_epoch = :epoch
            WHERE {SCOPE}
        """),
            {**scope, "epoch": epoch},
        )
    ).all()
    return rows if all(row.embedding is not None for row in rows) else []


async def vector_hits(db, scope, ids):
    if not ids:
        return []
    rows = await db.execute(
        text(f"""
            SELECT {HIT_COLUMNS}
            FROM document_chunks AS c JOIN resources AS r ON r.id = c.document_id
            WHERE {SCOPE} AND c.id IN (SELECT value FROM json_each(:ids))
        """),
        {**scope, "ids": json.dumps(ids)},
    )
    return rows.mappings().all()
