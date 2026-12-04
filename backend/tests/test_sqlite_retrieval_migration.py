import json
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy.exc import IntegrityError

from app import memories
from app.config import Config
from app.memory_retrieval import recall_preferences
from tests.test_foundation import make_client
from tests.test_semantic_index import FakeChineseEmbedder


def alembic(path):
    backend = Path(__file__).resolve().parents[1]
    config = AlembicConfig(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "migrations"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{path}")
    return config


def legacy_database(tmp_path):
    path = tmp_path / "test.db"
    command.upgrade(alembic(path), "0002")
    owner, source_uuid = uuid4(), uuid4()
    source = str(source_uuid)
    stored = f"knowledge/{owner}/{source}.md"
    contents = "高等数学复习：极限与导数。用例含论语。"
    source_data = {
        "filename": "notes.md",
        "title": "notes.md",
        "format": "md",
        "course_id": None,
        "storage_name": stored,
        "size_bytes": len(contents.encode()),
        "chunks": [{"id": "7", "text": contents, "location": "原段落7"}],
        "untrusted": True,
    }
    memory_id = memories.identity(str(owner), "备考")
    now = datetime.now(timezone.utc).isoformat(sep=" ")
    source_data["created_at"] = now
    token = uuid4().hex
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "INSERT INTO user VALUES (?, 'legacy@example.com', '', 1, 0, 0)",
            (str(owner),),
        )
        db.execute(
            "INSERT INTO accesstoken (token, user_id, created_at) VALUES (?, ?, ?)",
            (token, str(owner), now),
        )
        for ident, kind, revision, data in [
            (source, "knowledge_source", 5, source_data),
            (
                memory_id,
                "assistant_memory",
                1,
                {
                    "key": "备考",
                    "content": "高数练习优先复习导数和极限",
                    "status": "active",
                    "category": "study_preference",
                },
            ),
            (
                memories.identity(str(owner), ":settings"),
                "memory_settings",
                2,
                {
                    "privacy_epoch": 1,
                    "recall_enabled": True,
                    "suggestions_enabled": False,
                },
            ),
            (
                str(uuid5(NAMESPACE_URL, "assistant-integrations:" + str(owner))),
                "integration_settings",
                1,
                {"semantic_enabled": True, "qdrant_url": "obsolete"},
            ),
        ]:
            db.execute(
                "INSERT INTO resources VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    ident,
                    str(owner),
                    kind,
                    revision,
                    json.dumps(data, ensure_ascii=False),
                    now,
                    now,
                ),
            )
    original = tmp_path / "uploads" / stored
    original.parent.mkdir(parents=True)
    original.write_text(contents, encoding="utf-8")
    return str(owner), source, memory_id, token, source_data, original


def setup_cached_model(index, *, block, release, fail=False):
    seen = []
    index.models_dir.mkdir(parents=True)
    index.marker_path.write_text("BAAI/bge-small-zh-v1.5")
    vectors = index.root / "vectors"
    vectors.mkdir()
    (vectors / "legacy.sqlite").write_text("legacy derived data")

    class BlockingEmbedder(FakeChineseEmbedder):
        def embed(self, texts):
            if texts != ["初始化"]:
                block.set()
                assert release.wait(8)
            return super().embed(texts)

    def factory(**kwargs):
        seen.append(kwargs["local_files_only"])
        if fail:
            raise ValueError("broken cache")
        return BlockingEmbedder(**kwargs)

    index._embedder_factory = factory
    return seen


def read_rows(path, query):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(query).fetchall()


def wait_until(probe, timeout=6):
    deadline = time.monotonic() + timeout
    while True:
        value = probe()
        if value:
            return value
        assert time.monotonic() < deadline, "background vector work did not complete"
        time.sleep(0.025)


def login_existing(client, token):
    client.cookies.set("campus_session", token)
    response = client.get("/api/me")
    assert response.status_code == 200, response.text
    return {
        "X-CSRF-Token": client.get("/api/csrf").json()["csrf_token"],
        "Origin": "http://testserver",
    }


def test_upgrade_old_database_serves_keyword_then_rebuilds_both_indexes(tmp_path):
    owner, source, memory_id, token, source_data, original = legacy_database(tmp_path)
    client = make_client(tmp_path)
    blocked, release = threading.Event(), threading.Event()
    index = client.app.state.semantic_index
    seen = setup_cached_model(index, block=blocked, release=release)
    with client:
        try:
            assert client.get("/api/healthz").status_code == 200
            headers = login_existing(client, token)
            assert blocked.wait(4)
            assert seen == [True] and index.marker_path.is_file()
            assert not (index.root / "vectors").exists()
            assert read_rows(
                tmp_path / "test.db", "SELECT version_num FROM alembic_version"
            ) == [("0005",)]
            assert (
                read_rows(tmp_path / "test.db", "SELECT revision FROM chunk_vectors")
                == []
            )
            assert (
                read_rows(tmp_path / "test.db", "SELECT revision FROM memory_vectors")
                == []
            )
            original_detail = client.get("/api/knowledge/sources/" + source).json()
            assert (
                original_detail["data"] == source_data
                and original_detail["revision"] == 5
            )
            export = client.get("/api/data-export").json()
            assert original_detail in export["resources"]
            assert original.read_text() == source_data["chunks"][0]["text"]
            for query in ("高等数学", "论语", "论", '" OR * 论语'):
                result = client.post(
                    "/api/knowledge/search", json={"query": query}, headers=headers
                )
                assert result.status_code == 200, result.text
                assert result.json()["mode"] == "keyword"
                (hit,) = result.json()["items"]
                assert (hit["source_id"], hit["chunk_id"], hit["location"]) == (
                    source,
                    "7",
                    "原段落7",
                )
        finally:
            release.set()
        wait_until(
            lambda: (
                read_rows(tmp_path / "test.db", "SELECT memory_id FROM memory_vectors")
                == [(memory_id,)]
            )
        )
        assert read_rows(
            tmp_path / "test.db", "SELECT revision, privacy_epoch FROM chunk_vectors"
        ) == [(5, 1)]
        assert client.get("/api/integrations").json()["semantic"]["enabled"] is True
        knowledge = client.post(
            "/api/knowledge/search", json={"query": "微积分"}, headers=headers
        ).json()
        assert (
            knowledge["mode"] == "semantic+keyword"
            and knowledge["items"][0]["source_id"] == source
        )
        result = client.portal.call(recall_preferences, client.app, owner, "微积分")
        assert result["retrieval_mode"] == "semantic+keyword"
        assert [item["id"] for item in result["items"]] == [memory_id]


def test_rebuild_cannot_restore_deleted_document_or_forgotten_memory(tmp_path):
    _, source, memory_id, token, _, _ = legacy_database(tmp_path)
    blocked, release = threading.Event(), threading.Event()
    client = make_client(tmp_path)
    setup_cached_model(client.app.state.semantic_index, block=blocked, release=release)
    with client:
        try:
            headers = login_existing(client, token)
            assert blocked.wait(4)
            removed = client.request(
                "DELETE",
                "/api/knowledge/sources/" + source,
                json={"revision": 5},
                headers={**headers, "Idempotency-Key": "delete-old-document"},
            )
            assert removed.status_code == 200, removed.text
            proposal = client.post(
                f"/api/memories/{memory_id}/forget",
                json={"revision": 1},
                headers={**headers, "Idempotency-Key": "ask-to-forget"},
            )
            assert proposal.status_code == 200, proposal.text
            confirmed = client.post(
                "/api/memories/candidates/" + proposal.json()["id"] + "/confirm",
                json={"revision": proposal.json()["revision"]},
                headers={**headers, "Idempotency-Key": "confirm-forget"},
            )
            assert confirmed.status_code == 200, confirmed.text
            uploaded = client.post(
                "/api/knowledge/documents",
                files={"file": ("new.md", "保留新的微积分文档")},
                headers={**headers, "Idempotency-Key": "new-document"},
            )
            assert uploaded.status_code == 200, uploaded.text
        finally:
            release.set()
        new_source = uploaded.json()["id"]
        wait_until(
            lambda: (
                read_rows(tmp_path / "test.db", "SELECT chunk_id FROM chunk_vectors")
                == [(new_source + ":1",)]
            )
        )
        assert read_rows(
            tmp_path / "test.db", "SELECT document_id FROM document_chunks"
        ) == [(new_source,)]
        assert read_rows(
            tmp_path / "test.db",
            "SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH '高等数学'",
        ) == [(0,)]
        assert read_rows(
            tmp_path / "test.db", "SELECT count(*) FROM memory_vectors"
        ) == [(0,)]


def test_unavailable_cached_model_keeps_fts_and_old_configuration(tmp_path):
    _, source, _, token, _, _ = legacy_database(tmp_path)
    env = tmp_path / ".env"
    env.write_text("QDRANT_PATH=old-vector-cache\nQDRANT_URL=http://localhost:6333\n")
    assert Config(_env_file=env).app_mode == "local"
    client = make_client(tmp_path)
    seen = setup_cached_model(
        client.app.state.semantic_index,
        block=threading.Event(),
        release=threading.Event(),
        fail=True,
    )
    with client:
        headers = login_existing(client, token)
        wait_until(
            lambda: (
                client.get("/api/integrations").json()["semantic"]["status"] == "error"
            )
        )
        response = client.post(
            "/api/knowledge/search", json={"query": "论语"}, headers=headers
        )
        assert response.status_code == 200
        assert response.json()["mode"] == "keyword"
        assert response.json()["items"][0]["source_id"] == source
        assert seen == [True]


def test_failed_backfill_rolls_back_schema_and_can_retry(tmp_path):
    _, source, _, _, data, _ = legacy_database(tmp_path)
    path = tmp_path / "test.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE resources SET data = json_remove(data, '$.chunks[0].location') WHERE id = ?",
            (source,),
        )
    with pytest.raises(IntegrityError):
        command.upgrade(alembic(path), "head")
    assert read_rows(path, "SELECT version_num FROM alembic_version") == [("0002",)]
    assert (
        read_rows(path, "SELECT name FROM sqlite_schema WHERE name = 'document_chunks'")
        == []
    )
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE resources SET data = ? WHERE id = ?", (json.dumps(data), source)
        )
    command.upgrade(alembic(path), "head")
    assert read_rows(path, "SELECT source_chunk_id, revision FROM document_chunks") == [
        ("7", 5)
    ]


def test_source_revision_fts_and_vectors_commit_and_rollback_together(tmp_path):
    _, source, _, _, _, _ = legacy_database(tmp_path)
    path = tmp_path / "test.db"
    command.upgrade(alembic(path), "head")

    def counts(db, query):
        return (
            db.execute("SELECT revision FROM document_chunks").fetchall(),
            db.execute(
                "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?", (query,)
            ).fetchall(),
            db.execute("SELECT revision FROM chunk_vectors").fetchall(),
        )

    with closing(sqlite3.connect(path)) as db:
        db.execute(
            "INSERT INTO chunk_vectors VALUES (?, 5, 1, 512, zeroblob(2048))",
            (source + ":7",),
        )
        db.commit()
        initial = counts(db, "高等数学")
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """
            UPDATE resources SET revision = 6, data = json_set(data, '$.chunks[0].text', '化学实验材料')
            WHERE id = ?
        """,
            (source,),
        )
        assert counts(db, "高等数学") == ([(6,)], [], [])
        assert len(counts(db, "化学实验")[1]) == 1
        db.rollback()
        assert counts(db, "高等数学") == initial
        with db:
            db.execute("DELETE FROM resources WHERE id = ?", (source,))
        assert counts(db, "高等数学") == ([], [], [])
