"""Knowledge attachment ownership and model boundary integration."""

from uuid import uuid4
import json

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app import store
from app.db import Resource
from tests.test_agent import ToolModel, wait_run
from tests.test_foundation import make_client, register_login
from tests.test_memories import dbcall
from tests.test_knowledge_folders import assign, make_folder


def seed_source(c, text="Synthetic course material"):
    async def write(db, owner):
        r = Resource(
            owner_id=owner,
            kind="knowledge_source",
            data={
                "title": "synthetic.md",
                "filename": "synthetic.md",
                "format": "md",
                "course_id": None,
                "chunks": [{"id": "c1", "text": text, "location": "段落1"}],
            },
        )
        db.add(r)
        await db.flush()
        return store.view(r)

    return dbcall(c, write)


def thread(c, h):
    return c.post(
        "/api/agent/threads", json={}, headers={**h, "Idempotency-Key": str(uuid4())}
    ).json()["id"]


def test_source_attachment_owner_duplicate_and_empty_message(tmp_path):
    with make_client(tmp_path) as c:
        h = register_login(c)
        source = seed_source(c)
        tid = thread(c, h)
        c.app.state.agent_model_factory = lambda: ToolModel()

        def send(ids, message=""):
            return c.post(
                "/api/agent/runs",
                json={"thread_id": tid, "message": message, "source_ids": ids},
                headers={**h, "Idempotency-Key": str(uuid4())},
            )

        assert send([source["id"], source["id"]]).status_code == 422
        assert send([str(uuid4())], "read source").status_code == 404
        result = send([source["id"]])
        assert result.status_code == 200, result.text
        run = wait_run(c, result.json()["id"])
        assert run["data"]["status"] == "done"
        assert run["data"]["source_ids"] == [source["id"]]
        assert source["id"] in c.get(f"/api/agent/runs/{run['id']}/events?after=0").text
        c.post("/api/auth/logout", headers=h)
        h = register_login(c, "other@example.com")
        tid = thread(c, h)
        assert send([source["id"]], "read source").status_code == 404


def test_selected_folder_is_an_enforced_scope_in_an_actual_agent_turn(tmp_path):
    class FolderModel(ToolModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            if isinstance(messages[-1], ToolMessage):
                payload = json.loads(messages[-1].content)
                evidence = "；".join(item["content"] for item in payload["items"])
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content=evidence))])
            call = {
                "id": "folder-search", "type": "tool_call", "name": "scoped_rag_search",
                "args": {"query": "共享关键词"},
            }
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[call]))])

    with make_client(tmp_path) as c:
        h = register_login(c)
        folder = make_folder(c, h, "复习")
        a = seed_source(c, "共享关键词：本目录资料")
        b = seed_source(c, "共享关键词：外部资料")
        assert assign(c, h, a, folder["id"]).status_code == 200
        tid = thread(c, h)
        c.app.state.agent_model_factory = FolderModel

        def send(**overrides):
            return c.post(
                "/api/agent/runs", json={"thread_id": tid, "folder_id": folder["id"], **overrides},
                headers={**h, "Idempotency-Key": str(uuid4())},
            )

        assert send(folder_id=str(uuid4())).status_code == 404
        assert send(source_ids=[b["id"]]).status_code == 404
        result = send()
        assert result.status_code == 200, result.text
        run = wait_run(c, result.json()["id"])
        assert run["data"]["folder_id"] == folder["id"]
        assert run["data"]["status"] == "done"
        assert run["data"]["message"] == "总结这个文件夹的资料"
        events = c.get(f"/api/agent/runs/{run['id']}/events?after=0").text
        assert "本目录资料" in events
        assert "外部资料" not in events
