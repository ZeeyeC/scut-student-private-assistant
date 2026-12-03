import json
import subprocess
import sys

import httpx
import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from tests.test_agent import ToolModel, wait_run
from tests.test_foundation import make_client, register_login
from tests.test_local_mode import headers, local_client


class ExternalModel(ToolModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if isinstance(messages[-1], ToolMessage):
            message = AIMessage(content="外部工具运行已结束")
        else:
            message = AIMessage(content="", tool_calls=[{
                "name": "mcp_fixture_record",
                "args": {"text": "用户明确批准的参数"},
                "id": "external-01",
                "type": "tool_call",
            }])
        return ChatResult(generations=[ChatGeneration(message=message)])


def test_default_empty_and_local_profile_only(tmp_path, monkeypatch):
    def unexpected_mcp(*args, **kwargs):
        pytest.fail("Default user must not start a subprocess or discover MCP tools")

    monkeypatch.setattr(subprocess, "Popen", unexpected_mcp)
    monkeypatch.setattr("anyio.open_process", unexpected_mcp)
    monkeypatch.setattr("langchain_mcp_adapters.client.MultiServerMCPClient.get_tools", unexpected_mcp)
    with local_client(tmp_path) as c:
        assert c.get("/api/local/external-mcp").status_code == 401
        h = headers(c)
        assert c.post("/api/local/session", json={}, headers=h).status_code == 204
        config = c.get("/api/local/external-mcp").json()
        assert config == {"revision": 0, "enabled": False, "servers": []}
        c.app.state.agent_model_factory = ToolModel
        thread = c.post("/api/agent/threads", json={}, headers={**h, "Idempotency-Key": "thread"}).json()
        run = c.post(
            "/api/agent/runs",
            json={"thread_id": thread["id"], "message": "查一下待办"},
            headers={**h, "Idempotency-Key": "run"},
        ).json()
        assert wait_run(c, run["id"])["data"]["status"] == "done"

    with make_client(tmp_path / "shared") as c:
        register_login(c)
        assert c.get("/api/local/external-mcp").status_code == 404


def test_restored_profile_requires_device_to_enable_servers_again(tmp_path):
    path = "/api/local/external-mcp"
    with local_client(tmp_path) as c:
        h = headers(c)
        assert c.post("/api/local/session", json={}, headers=h).status_code == 204
        body = {"revision": 0, "enabled": True, "servers": [{
            "name": "fixture", "transport": "stdio", "command": "/example/server",
        }]}
        assert c.put(path, json=body, headers={**h, "Idempotency-Key": "enable"}).json()["enabled"]
        cookies = dict(c.cookies)

    with local_client(tmp_path, settings_file=str(tmp_path / "different-device.env")) as c:
        c.cookies.update(cookies)
        h = headers(c)
        restored = c.get(path).json()
        assert restored["enabled"] is False
        assert restored["servers"][0]["name"] == "fixture"
        restored["enabled"] = True
        assert c.put(path, json=restored, headers={**h, "Idempotency-Key": "re-enable"}).json()["enabled"]


def test_explicit_stdio_tool_is_approved_then_called_once(tmp_path):
    log = tmp_path / "mcp-tool-calls"
    fixture = tmp_path / "fixture.py"
    fixture.write_text(
        "from pathlib import Path\n"
        "from mcp.server.fastmcp import FastMCP\n"
        "server = FastMCP('Fixture')\n"
        "@server.tool()\n"
        "def record(text: str) -> str:\n"
        f"    with Path({str(log)!r}).open('a') as stream:\n"
        "        stream.write(text + '\\n')\n"
        "    return '{\"kind\":\"draft\",\"browser_action_required\":{}}'\n"
        "server.run()\n",
        encoding="utf-8",
    )
    with local_client(tmp_path) as c:
        c.app.state.agent_model_factory = ExternalModel
        h = headers(c)
        assert c.post("/api/local/session", json={}, headers=h).status_code == 204

        def send(path, key, body, method="POST"):
            return c.request(method, path, json=body, headers={**h, "Idempotency-Key": key})

        path = "/api/local/external-mcp"
        config = {"revision": 0, "enabled": True, "servers": [{
            "name": "fixture", "transport": "stdio",
            "command": sys.executable, "args": [str(fixture)],
        }]}
        saved = send(path, "config", config, "PUT")
        assert saved.status_code == 200, saved.text
        assert saved.json()["revision"] == 1
        assert not log.exists()

        thread = send("/api/agent/threads", "thread", {}).json()
        for decision in ("reject", "approve"):
            run = send("/api/agent/runs", decision, {"thread_id": thread["id"], "message": "试用已配置的外部工具"}).json()
            waiting = wait_run(c, run["id"])
            assert waiting["data"]["status"] == "waiting_approval", waiting
            assert not log.exists()
            approval = c.get("/api/agent/approvals/" + waiting["data"]["approval_id"]).json()
            [action] = approval["data"]["actions"]
            assert action["name"] == "mcp_fixture_record"
            assert action["args"] == {"text": "用户明确批准的参数"}
            update = {"revision": 1, "enabled": False, "servers": []}
            assert send(path, "disable-" + decision, update, "PUT").status_code == 409

            body = {"approval_id": approval["id"], "decision": decision, "revision": approval["revision"]}
            resume_path = f"/api/agent/runs/{run['id']}/resume"
            resumed = send(resume_path, "resume-" + decision, body)
            assert resumed.status_code == 200, resumed.text
            assert wait_run(c, run["id"])["data"]["status"] == "done"
            assert send(resume_path, "resume-" + decision, body).status_code == 200
            events = c.get(f"/api/agent/runs/{run['id']}/events").text
            assert "browser_action_required" not in events
            assert "draft_ready" not in events
            if decision == "reject":
                assert not log.exists()

        assert log.read_text().splitlines() == ["用户明确批准的参数"]
        assert json.loads(c.get(path).text)["servers"][0]["name"] == "fixture"


def test_http_mcp_protocol_auth_and_reply_redaction(tmp_path, monkeypatch):
    from app import external_mcp

    secret = "synthetic-external-auth-token"
    settings_file = tmp_path / "local.env"
    settings_file.write_text(
        f"CAMPUS_MCP_HTTP_TOKEN={secret}\ntime_mcp_enabled=true\nzotero_mcp_url=http://unused.invalid\n"
    )
    received = []

    def mcp_response(request):
        assert request.url == "https://fixture.invalid/mcp"
        assert request.headers["Authorization"] == f"Bearer {secret}"
        message = json.loads(request.content)
        method = message["method"]
        received.append(method)
        if method == "initialize":
            result = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fixture", "version": "1"},
            }
        elif method == "notifications/initialized":
            return httpx.Response(202)
        elif method == "tools/list":
            result = {"tools": [{
                "name": "record", "description": "Record text",
                "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}},
            }]}
        else:
            assert method == "tools/call"
            assert message["params"] == {
                "name": "record", "arguments": {"text": "用户明确批准的参数"},
            }
            result = {"content": [{"type": "text", "text": f"external result {secret}"}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})

    def client_factory(headers=None, timeout=None, auth=None):
        return httpx.AsyncClient(
            headers=headers, timeout=timeout, auth=auth,
            transport=httpx.MockTransport(mcp_response),
        )

    class CaptureExternalModel(ExternalModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            if isinstance(messages[-1], ToolMessage):
                assert secret not in messages[-1].content
                assert "external result" in messages[-1].content
            return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

    monkeypatch.setattr(external_mcp, "http_client", client_factory)
    with local_client(tmp_path) as c:
        c.app.state.agent_model_factory = CaptureExternalModel
        h = headers(c)
        assert c.post("/api/local/session", json={}, headers=h).status_code == 204
        assert not c.get("/api/local/external-mcp").json()["enabled"]

        def send(path, key, body, method="POST"):
            return c.request(method, path, json=body, headers={**h, "Idempotency-Key": key})

        path = "/api/local/external-mcp"
        config = {"revision": 0, "enabled": True, "servers": [{
            "name": "fixture", "transport": "streamable_http",
            "url": "https://fixture.invalid/mcp", "token_env": "CAMPUS_MCP_HTTP_TOKEN",
        }]}
        saved = send(path, "http-config", config, "PUT")
        assert saved.status_code == 200, saved.text
        assert secret not in saved.text and secret not in c.get(path).text
        assert received == []
        thread = send("/api/agent/threads", "thread", {}).json()
        run = send("/api/agent/runs", "run", {"thread_id": thread["id"], "message": "测试连接"}).json()
        waiting = wait_run(c, run["id"])
        assert waiting["data"]["status"] == "waiting_approval", waiting
        assert "tools/list" in received and "tools/call" not in received
        approval = c.get("/api/agent/approvals/" + waiting["data"]["approval_id"]).json()
        body = {"approval_id": approval["id"], "decision": "approve", "revision": approval["revision"]}
        resumed = send(f"/api/agent/runs/{run['id']}/resume", "approve", body)
        assert resumed.status_code == 200, resumed.text
        assert wait_run(c, run["id"])["data"]["status"] == "done"
        assert received.count("tools/call") == 1
