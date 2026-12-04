import base64
import sqlite3
from contextlib import closing
from contextvars import ContextVar
from uuid import uuid4

import numpy as np
import pytest
from alembic import command
from fastapi import HTTPException
from sqlalchemy import text

from app.knowledge_agent import research_tools
from app.semantic_index import VECTOR_DIM
from tests.test_agent import ToolModel
from tests.test_foundation import make_client, register_login
from tests.test_knowledge import upload
from tests.test_knowledge_library import seed
from tests.test_sqlite_retrieval_migration import alembic, wait_until

FOLDERS = "/api/knowledge/folders"


def write(client, headers, path, payload, method="POST", *, key=None):
    return client.request(
        method,
        path,
        json=payload,
        headers={
            **headers,
            "Idempotency-Key": key or str(uuid4()),
        },
    )


def make_folder(client, headers, name, parent_id=None, scope_type="general"):
    response = write(
        client,
        headers,
        FOLDERS,
        {
            "name": name,
            "parent_id": parent_id,
            "scope_type": scope_type,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def assign(client, headers, document, folder_id, **kwargs):
    return write(
        client,
        headers,
        f"/api/knowledge/sources/{document['id']}/folder",
        {"folder_id": folder_id, "revision": document["revision"]},
        "PATCH",
        **kwargs,
    )


def test_nested_folder_move_and_cascade_preserve_document(tmp_path):
    with make_client(tmp_path) as client:
        headers = register_login(client)
        root = make_folder(client, headers, "数值计算", scope_type="course")
        child = make_folder(client, headers, "迭代", root["id"], "project")
        leaf = make_folder(client, headers, "资料", child["id"])
        assert leaf["path"] == "数值计算 / 迭代 / 资料"
        original = "原始课程资料".encode()
        document = upload(client, headers, name="notes.md", raw=original).json()
        owner = client.get("/api/me").json()["id"]
        assert (
            assign(client, headers, document, leaf["id"], key="bind").json()["revision"]
            == 2
        )
        assert (
            assign(client, headers, document, leaf["id"], key="bind").status_code == 200
        )
        assert assign(client, headers, document, None).status_code == 409

        path = f"{FOLDERS}/{root['id']}"
        payload = {
            "name": "数值算法",
            "parent_id": leaf["id"],
            "revision": 1,
            "scope_type": "course",
        }
        assert write(client, headers, path, payload, "PATCH").status_code == 422
        payload["parent_id"] = root["id"]
        assert write(client, headers, path, payload, "PATCH").status_code == 422
        payload["parent_id"] = None
        renamed = write(client, headers, path, payload, "PATCH").json()
        assert (
            client.get(f"{FOLDERS}/{leaf['id']}").json()["path"]
            == "数值算法 / 迭代 / 资料"
        )

        before = client.get("/api/data-export").json()
        assert {folder["id"] for folder in before["folders"]} == {
            root["id"],
            child["id"],
            leaf["id"],
        }
        assert any(
            item["id"] == document["id"] and item["folder_id"] == leaf["id"]
            for item in before["resources"]
        )
        assert (
            write(client, headers, path, {"revision": 1}, "DELETE").status_code == 409
        )
        assert (
            write(
                client,
                headers,
                path,
                {"revision": renamed["revision"]},
                "DELETE",
                key="delete",
            ).status_code
            == 200
        )
        assert (
            write(
                client,
                headers,
                path,
                {"revision": renamed["revision"]},
                "DELETE",
                key="delete",
            ).status_code
            == 200
        )
        assert client.get(FOLDERS).json() == []
        detail = client.get(f"/api/knowledge/sources/{document['id']}").json()
        assert detail.get("folder_id") is None and detail["revision"] == 3
        stored = detail["data"]["storage_name"]
        assert (tmp_path / "uploads" / stored).read_bytes() == original
        assert (
            base64.b64decode(
                client.get("/api/data-export").json()["knowledge_files_base64"][stored]
            )
            == original
        )
        assert str(owner) in stored
        assert client.post(
            "/api/knowledge/search", headers=headers, json={"query": "课程"}
        ).json()["items"]


def test_folder_writes_and_cleanup_are_owner_scoped(tmp_path):
    with make_client(tmp_path) as client:
        alice = register_login(client)
        private = make_folder(client, alice, "私有资料")
        client.post("/api/auth/logout", headers=alice)
        bob = register_login(client, "bob@example.com")
        own = make_folder(client, bob, "公开讲义")
        document = upload(client, bob).json()
        assert client.get(f"{FOLDERS}/{private['id']}").status_code == 404
        assert (
            write(
                client, bob, FOLDERS, {"name": "混入", "parent_id": private["id"]}
            ).status_code
            == 404
        )
        assert (
            write(
                client,
                bob,
                f"{FOLDERS}/{own['id']}",
                {
                    "name": "混入",
                    "parent_id": private["id"],
                    "revision": 1,
                },
                "PATCH",
            ).status_code
            == 404
        )
        assert assign(client, bob, document, private["id"]).status_code == 404
        assert (
            client.get(
                "/api/knowledge/library", params={"folder_id": private["id"]}
            ).status_code
            == 404
        )
        assert (
            write(
                client, bob, "/api/data-delete", {"confirmation": "删除我的所有数据"}
            ).status_code
            == 200
        )
        assert client.get(FOLDERS).json() == []
        with closing(sqlite3.connect(tmp_path / "test.db")) as db:
            assert db.execute("SELECT id FROM folders").fetchall() == [(private["id"],)]


class EqualEmbedder:
    def embed(self, texts):
        return [np.ones(VECTOR_DIM) for _ in texts]

    def query_embed(self, query):
        return [np.ones(VECTOR_DIM)]


def test_scoped_tools_isolate_both_retrieval_paths(tmp_path):
    client = make_client(tmp_path)
    client.app.state.agent_model_factory = ToolModel
    with client:
        headers = register_login(client)
        owner = client.get("/api/me").json()["id"]
        course = seed(client, "course", {"name": "数学"})
        a = make_folder(client, headers, "A")
        b = make_folder(client, headers, "B")
        child = make_folder(client, headers, "子目录", a["id"])
        first = upload(client, headers, name="A.md", raw="共同关键词 A".encode()).json()
        second = upload(
            client, headers, name="B.md", raw="共同关键词 B".encode()
        ).json()
        assert assign(client, headers, first, child["id"]).status_code == 200
        assert assign(client, headers, second, b["id"]).status_code == 200
        assert (
            write(
                client,
                headers,
                f"/api/knowledge/sources/{first['id']}/course",
                {"revision": 2, "course_id": course},
                "PATCH",
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/api/knowledge/library",
                params={"folder_id": a["id"], "course_id": course},
            ).json()["total"]
            == 1
        )

        async def invoke(name, args):
            ctx = ContextVar("task2a_test_scope", default={"folder_id": a["id"]})
            tools = {tool.name: tool for tool in research_tools(client.app, owner, ctx)}
            return await tools[name].ainvoke(args)

        args = {"query": "共同关键词", "top_k": 20, "course_id": course}
        keyword = client.portal.call(invoke, "scoped_rag_search", args)
        assert [hit["document_id"] for hit in keyword["items"]] == [first["id"]]
        assert keyword["items"][0]["folder_path"] == "A / 子目录"
        assert keyword["items"][0]["source_type"] == "fts5"
        with pytest.raises(HTTPException) as error:
            client.portal.call(
                invoke, "read_knowledge_source", {"source_id": second["id"]}
            )
        assert error.value.status_code == 404
        with pytest.raises(HTTPException):
            client.portal.call(
                invoke,
                "scoped_rag_search",
                {"query": "共同关键词", "folder_id": b["id"]},
            )
        assert (
            client.portal.call(
                invoke, "scoped_rag_search", args | {"document_ids": [second["id"]]}
            )["items"]
            == []
        )
        listing = client.portal.call(invoke, "list_documents", {})
        assert [item["id"] for item in listing["documents"]] == [first["id"]]
        assert {item["id"] for item in listing["folders"]} == {a["id"], child["id"]}

        index = client.app.state.semantic_index
        index._embedder = EqualEmbedder()
        index._status = "ready"
        assert (
            write(
                client, headers, "/api/integrations/semantic", {"enabled": True}, "PUT"
            ).status_code
            == 200
        )

        async def indexed():
            async with client.app.state.sessions() as db:
                return (
                    await db.execute(text("SELECT count(*) FROM chunk_vectors"))
                ).scalar_one()

        wait_until(lambda: client.portal.call(indexed) == 2)
        hybrid = client.portal.call(invoke, "scoped_rag_search", args)
        assert [hit["document_id"] for hit in hybrid["items"]] == [first["id"]]
        assert hybrid["items"][0]["source_type"] == "hybrid"
        vector = client.portal.call(
            invoke, "scoped_rag_search", {"query": "unmatched", "top_k": 1}
        )
        assert [hit["document_id"] for hit in vector["items"]] == [first["id"]]
        assert vector["items"][0]["source_type"] == "vector"
        assert (
            write(
                client,
                headers,
                f"{FOLDERS}/{child['id']}",
                {
                    "name": child["name"],
                    "parent_id": b["id"],
                    "revision": child["revision"],
                },
                "PATCH",
            ).status_code
            == 200
        )
        assert client.portal.call(invoke, "scoped_rag_search", args)["items"] == []


def test_0003_upgrade_preserves_course_and_fts(tmp_path):
    path = tmp_path / "test.db"
    config = alembic(path)
    command.upgrade(config, "0003")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
            INSERT INTO resources (id, owner_id, kind, revision, data, created_at, updated_at)
            VALUES ('source', 'owner', 'knowledge_source', 7,
              '{"course_id":"course","chunks":[{"id":"1","text":"针织资料","location":"片段"}]}',
              '2026-12-04', '2026-12-04')
        """)
    command.upgrade(config, "head")
    with closing(sqlite3.connect(path)) as db:
        assert db.execute(
            "SELECT revision, folder_id, json_extract(data,'$.course_id') FROM resources"
        ).fetchone() == (7, None, "course")
        assert db.execute(
            "SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH '针织资料'"
        ).fetchone() == (1,)
