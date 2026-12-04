import json
from contextvars import ContextVar

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import text

from app import knowledge_index, memories
from app.agent import student_agent, transaction
from app.knowledge_agent import research_tools
from app.store import owned
from tests.test_agent import ToolModel, wait_run
from tests.test_foundation import make_client, register_login
from tests.test_knowledge import upload
from tests.test_knowledge_folders import EqualEmbedder, assign, make_folder, write
from tests.test_sqlite_retrieval_migration import wait_until


class OrganizationModel(ToolModel):
    actions: list[dict]

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if isinstance(messages[-1], ToolMessage):
            return super()._generate(messages, stop, run_manager, **kwargs)
        calls = [dict(action, id=f"organize-{index}", type="tool_call") for index, action in enumerate(self.actions)]
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=calls))])


def action(name, plan):
    return {"name": name, "args": {"plan": plan}}


def start(client, headers, actions, **payload):
    client.app.state.agent_model_factory = lambda: OrganizationModel(actions=actions)
    thread = write(client, headers, "/api/agent/threads", {}).json()
    response = write(client, headers, "/api/agent/runs", {"thread_id": thread["id"], "message": "整理资料", **payload})
    assert response.status_code == 200, response.text
    run = wait_run(client, response.json()["id"])
    assert run["data"]["status"] == "waiting_approval", run
    approval = client.get("/api/agent/approvals/" + run["data"]["approval_id"]).json()
    return run, approval


def decide(client, headers, run, approval, decision="approve", **kwargs):
    return write(client, headers, f"/api/agent/runs/{run['id']}/resume", {
        "approval_id": approval["id"], "revision": approval["revision"], "decision": decision,
    }, **kwargs)


def move(document, destination, **options):
    return {
        "document_id": document["id"], "revision": document["revision"],
        "destination": destination, **options,
    }


def batch(first, second):
    return action("move_and_tag_documents", {
        "new_folders": [
            {"ref": "research", "name": "复习课题", "scope_type": "project"},
            {"ref": "papers", "name": "资料", "parent": {"new_folder_ref": "research"}},
        ],
        "moves": [move(first, {"new_folder_ref": "papers"}, tags=["期末"]), move(second, {"new_folder_ref": "papers"})],
    })


def source(client, document):
    return client.get(f"/api/knowledge/sources/{document['id']}").json()


def upload_pair(client, headers):
    return [upload(client, headers, name=name, raw="磁滞实验笔记".encode()).json() for name in ("实验.md", "笔记.md")]


def test_reject_preserves_folders_sources_and_revisions(tmp_path):
    with make_client(tmp_path) as client:
        headers = register_login(client)
        first, second = upload_pair(client, headers)
        prior = [source(client, doc) for doc in (first, second)]
        run, approval = start(client, headers, [batch(first, second)])
        preview = approval["data"]["knowledge_preview"]
        assert [folder["path"] for folder in preview["new_folders"]] == ["复习课题", "复习课题 / 资料"]
        assert [row["title"] for row in preview["moves"]] == ["实验.md", "笔记.md"]
        assert all(row["from_path"] is None and row["to_path"] == "复习课题 / 资料" for row in preview["moves"])
        events = client.get(f"/api/agent/runs/{run['id']}/events").text.splitlines()
        pending = next(json.loads(line[6:]) for line in events if line.startswith("data: ") and "approval_required" in line)
        assert pending["payload"]["knowledge_preview"] == preview
        assert client.get("/api/knowledge/folders").json() == []
        assert [source(client, doc) for doc in (first, second)] == prior
        assert decide(client, headers, run, approval, "reject").status_code == 200
        assert wait_run(client, run["id"])["data"]["status"] == "done"
        assert client.get("/api/knowledge/folders").json() == []
        assert [source(client, doc) for doc in (first, second)] == prior


def test_approve_keeps_fts_and_vectors_in_the_new_scope_immediately(tmp_path, monkeypatch):
    with make_client(tmp_path) as client:
        headers = register_login(client)
        owner = client.get("/api/me").json()["id"]
        old = make_folder(client, headers, "原文件夹")
        first, second = upload_pair(client, headers)
        first, second = [assign(client, headers, doc, old["id"]).json() for doc in (first, second)]
        index = client.app.state.semantic_index
        index._embedder = EqualEmbedder()
        index._status = "ready"
        assert write(client, headers, "/api/integrations/semantic", {"enabled": True}, "PUT").status_code == 200

        async def vector_rows():
            async with client.app.state.sessions() as db:
                return (await db.execute(text("SELECT chunk_id, revision FROM chunk_vectors ORDER BY chunk_id"))).all()

        wait_until(lambda: len(client.portal.call(vector_rows)) == 2)
        before_vectors = client.portal.call(vector_rows)
        monkeypatch.setattr(index, "schedule", lambda: None)
        run, approval = start(client, headers, [batch(first, second)])
        assert decide(client, headers, run, approval, key="organized").status_code == 200
        done = wait_run(client, run["id"])
        assert done["data"]["status"] == "done", done
        assert decide(client, headers, run, approval, key="organized").status_code == 200
        assert decide(client, headers, run, approval, key="same-decision-fresh-key").status_code == 200

        folders = client.get("/api/knowledge/folders").json()
        assert len(folders) == 3
        target = next(folder for folder in folders if folder["path"] == "复习课题 / 资料")
        assert [source(client, doc)["folder_id"] for doc in (first, second)] == [target["id"]] * 2
        assert [source(client, doc)["revision"] for doc in (first, second)] == [3, 3]
        assert source(client, first)["data"]["tags"] == ["期末"]
        assert client.portal.call(vector_rows) == [(ident, revision + 1) for ident, revision in before_vectors]

        async def search(folder_id, query):
            scope = ContextVar("test_organization_scope", default=None)
            tool = next(t for t in research_tools(client.app, owner, scope) if t.name == "scoped_rag_search")
            return (await tool.ainvoke({"folder_id": folder_id, "query": query}))["items"]

        for query, source_type in (("磁滞实验", "hybrid"), ("unmatched", "vector")):
            hits = client.portal.call(search, target["id"], query)
            assert {hit["source_type"] for hit in hits} == {source_type}
            assert {hit["document_id"] for hit in hits} == {first["id"], second["id"]}
            assert client.portal.call(search, old["id"], query) == []
        index._status = "disabled"
        hits = client.portal.call(search, target["id"], "磁滞实验")
        assert {hit["source_type"] for hit in hits} == {"fts5"}
        assert {hit["document_id"] for hit in hits} == {first["id"], second["id"]}
        assert client.portal.call(search, old["id"], "磁滞实验") == []


def test_approved_move_never_restores_vectors_from_a_stale_epoch_or_revision(tmp_path, monkeypatch):
    with make_client(tmp_path) as client:
        headers = register_login(client)
        owner = client.get("/api/me").json()["id"]
        index = client.app.state.semantic_index
        monkeypatch.setattr(index, "schedule", lambda: None)
        first, second = upload_pair(client, headers)
        assert write(client, headers, "/api/integrations/semantic", {"enabled": True}, "PUT").status_code == 200

        async def seed_stale_vectors():
            async with transaction(client.app) as db:
                settings = await memories.settings(db, owner)
                current_epoch = settings.data["privacy_epoch"]
                await db.execute(text("""
                    INSERT INTO chunk_vectors (chunk_id, revision, privacy_epoch, dim, embedding)
                    SELECT id, revision - :revision_offset, :epoch, 512, zeroblob(2048)
                    FROM document_chunks WHERE document_id = :document_id
                """), [
                    {"document_id": first["id"], "revision_offset": 0, "epoch": current_epoch - 1},
                    {"document_id": second["id"], "revision_offset": 1, "epoch": current_epoch},
                ])

        async def vector_count():
            async with client.app.state.sessions() as db:
                return await db.scalar(text("SELECT count(*) FROM chunk_vectors"))

        client.portal.call(seed_stale_vectors)
        assert client.portal.call(vector_count) == 2
        run, approval = start(client, headers, [batch(first, second)])
        assert decide(client, headers, run, approval).status_code == 200
        done = wait_run(client, run["id"])
        assert done["data"]["status"] == "done", done
        assert source(client, first)["revision"] == source(client, second)["revision"] == 2
        assert client.portal.call(vector_count) == 0


def test_standalone_creation_checks_capability_and_recovers_after_restart(tmp_path):
    create = action("create_material_folder", {"name": " 光学 "})
    with make_client(tmp_path) as client:
        headers = register_login(client)
        owner = client.get("/api/me").json()["id"]
        run, approval = start(client, headers, [create])

        async def bypass():
            graph = student_agent(client.app, owner)
            tool = graph.nodes["tools"].bound.tools_by_name["create_material_folder"]
            await tool.ainvoke(create["args"])

        with pytest.raises(ValueError, match="需要服务端用户确认"):
            client.portal.call(bypass)
        assert approval["data"]["knowledge_preview"]["new_folders"][0]["path"] == "光学"
        assert client.get("/api/knowledge/folders").json() == []
        cookies = dict(client.cookies)

    with make_client(tmp_path) as client:
        client.cookies.update(cookies)
        client.app.state.agent_model_factory = lambda: OrganizationModel(actions=[create])
        assert decide(client, headers, run, approval).status_code == 200
        assert wait_run(client, run["id"])["data"]["status"] == "done"
        assert [folder["path"] for folder in client.get("/api/knowledge/folders").json()] == ["光学"]


@pytest.mark.parametrize("case", ["foreign", "source_scope", "destination_scope", "multiple_actions"])
def test_invalid_organization_cannot_be_approved_and_can_be_rejected(tmp_path, case):
    with make_client(tmp_path) as client:
        if case == "foreign":
            foreign_headers = register_login(client, "bob@example.com")
            foreign = upload(client, foreign_headers).json()
            client.post("/api/auth/logout", headers=foreign_headers)
        headers = register_login(client)
        selected = make_folder(client, headers, "本轮范围")
        outside = make_folder(client, headers, "另一个目录")
        first, second = upload_pair(client, headers)
        first = assign(client, headers, first, selected["id"]).json()
        destination = {"folder_id": selected["id"]}
        if case == "foreign":
            first = foreign
        elif case == "source_scope":
            first = second
        elif case == "destination_scope":
            destination = {"folder_id": outside["id"]}
        actions = [action("move_and_tag_documents", {"moves": [move(first, destination)]})]
        if case == "multiple_actions":
            actions.append(action("create_material_folder", {"name": "另建"}))
        run, approval = start(client, headers, actions, folder_id=selected["id"])
        assert "knowledge_preview" not in approval["data"]
        assert approval["data"]["knowledge_preview_error"]
        assert decide(client, headers, run, approval).status_code == 409
        assert decide(client, headers, run, approval, "reject").status_code == 200
        assert wait_run(client, run["id"])["data"]["status"] == "done"
        assert {row["id"] for row in client.get("/api/knowledge/folders").json()} == {selected["id"], outside["id"]}


def test_stale_source_version_blocks_the_complete_plan_before_resume(tmp_path):
    with make_client(tmp_path) as client:
        headers = register_login(client)
        owner = client.get("/api/me").json()["id"]
        first, second = upload_pair(client, headers)
        run, approval = start(client, headers, [batch(first, second)])

        async def change_second():
            async with transaction(client.app) as db:
                item = await owned(db, owner, second["id"], "knowledge_source")
                item.revision += 1

        client.portal.call(change_second)
        assert decide(client, headers, run, approval).status_code == 409
        assert client.get("/api/knowledge/folders").json() == []
        assert source(client, first)["revision"] == first["revision"]
        assert client.get(f"/api/agent/runs/{run['id']}").json()["data"]["status"] == "waiting_approval"


def test_failure_after_first_update_rolls_back_folders_sources_and_approval_use(tmp_path, monkeypatch):
    with make_client(tmp_path) as client:
        headers = register_login(client)
        first, second = upload_pair(client, headers)
        prior = [source(client, doc) for doc in (first, second)]
        original = knowledge_index.update_document_organization
        calls = []

        async def fail_on_second(db, document, folder_id, tags):
            calls.append(document.id)
            if document.id == second["id"]:
                raise RuntimeError("failed second update")
            await original(db, document, folder_id, tags)

        monkeypatch.setattr(knowledge_index, "update_document_organization", fail_on_second)
        run, approval = start(client, headers, [batch(first, second)])
        assert decide(client, headers, run, approval).status_code == 200
        assert wait_run(client, run["id"])["data"]["status"] == "failed"
        assert calls == [first["id"], second["id"]]
        assert client.get("/api/knowledge/folders").json() == []
        assert [source(client, doc) for doc in (first, second)] == prior
        assert client.get(f"/api/agent/approvals/{approval['id']}").json()["data"]["used"] == []
