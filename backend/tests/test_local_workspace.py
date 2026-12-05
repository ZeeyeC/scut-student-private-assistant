"""Tests for Task 3C: authorized local homework workspace sandbox, read/parse, and HITL diff writes."""

from __future__ import annotations

import json
import zipfile
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app import local_workspace
from app.main import create_app
from tests.test_agent import ToolModel, wait_run

ORIGIN = "http://127.0.0.1:5173"


def make_local_client(tmp_path: Path) -> TestClient:
    app_data = tmp_path / "app_data"
    app_data.mkdir(parents=True, exist_ok=True)
    return TestClient(
        create_app(
            {
                "app_mode": "local",
                "database_url": f"sqlite+aiosqlite:///{app_data}/campus.db",
                "upload_dir": str(app_data / "uploads"),
                "agent_db_path": str(app_data / "agent.db"),
                "settings_file": str(app_data / ".env"),
                "public_origin": ORIGIN,
                "secure_cookie": False,
                "model_api_key": "",
                "text_model": "",
                "vision_model": "",
                "scut_adapter_path": "",
            }
        ),
        base_url=ORIGIN,
        client=("127.0.0.1", 12345),
    )


def local_login(client: TestClient) -> dict[str, str]:
    csrf = client.get("/api/csrf").json()["csrf_token"]
    headers = {"X-CSRF-Token": csrf, "Origin": ORIGIN}
    res = client.post("/api/local/session", json={}, headers=headers)
    assert res.status_code == 204, res.text
    return headers


def put_workspaces(
    client: TestClient,
    headers: dict[str, str],
    revision: int,
    directories: list[str],
    key: str | None = None,
):
    return client.put(
        "/api/local/workspaces",
        json={"revision": revision, "directories": directories},
        headers={**headers, "Idempotency-Key": key or f"ws-{uuid4()}"},
    )


def make_minimal_pdf(text: str) -> bytes:
    """Create a valid minimal single-page PDF containing ASCII text."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        b"4 0 obj << /Length " + str(len(stream)).encode() + b" >> stream\n" + stream + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    buf = BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n".encode())
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode())
    buf.write(
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    )
    return buf.getvalue()


def make_minimal_docx(text: str) -> bytes:
    """Create a minimal valid DOCX ZIP archive."""
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body>"
            "</w:document>",
        )
    return buf.getvalue()


class ScriptedToolModel(ToolModel):
    calls: list[dict]

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if isinstance(messages[-1], ToolMessage):
            return ChatResult(
                generations=[
                    ChatGeneration(
                        message=AIMessage(content="工具执行结果：" + str(messages[-1].content)[:400])
                    )
                ]
            )
        tool_calls = [
            {**call, "id": f"ws-call-{idx}", "type": "tool_call"}
            for idx, call in enumerate(self.calls)
        ]
        return ChatResult(
            generations=[ChatGeneration(message=AIMessage(content="", tool_calls=tool_calls))]
        )


def test_workspace_settings_validation_and_blacklist(tmp_path):
    homework = tmp_path / "homework"
    homework.mkdir()
    single_file = homework / "note.txt"
    single_file.write_text("hello", encoding="utf-8")

    with make_local_client(tmp_path) as client:
        headers = local_login(client)
        initial = client.get("/api/local/workspaces").json()
        assert initial == {"revision": 0, "directories": []}

        # Reject home directory, filesystem root, /System, /etc, app data dir, file path, nonexistent dir
        for bad in (
            "/",
            str(Path.home()),
            "/System",
            "/etc",
            str(tmp_path / "app_data"),
            str(tmp_path / "app_data" / "uploads"),
            str(single_file),
            str(tmp_path / "does-not-exist"),
            "relative/homework",
        ):
            res = put_workspaces(client, headers, 0, [bad])
            assert res.status_code == 422, f"Expected 422 for {bad}, got {res.status_code}: {res.text}"

        # Accept valid homework directory and deduplicate
        ok = put_workspaces(client, headers, 0, [str(homework), str(homework)])
        assert ok.status_code == 200, ok.text
        data = ok.json()
        assert data["revision"] == 1
        assert data["directories"] == [str(homework.resolve())]

        # Stale revision -> 409
        stale = put_workspaces(client, headers, 0, [])
        assert stale.status_code == 409

        # Remove directory
        removed = put_workspaces(client, headers, 1, [])
        assert removed.status_code == 200
        assert removed.json() == {"revision": 2, "directories": []}


def test_sandbox_blocks_unauthorized_traversal_and_symlink_escape(tmp_path):
    allowed = tmp_path / "allowed_hw"
    allowed.mkdir()
    outside = tmp_path / "secret_outside"
    outside.mkdir()
    secret_file = outside / "secret.txt"
    secret_file.write_text("TOP_SECRET_DATA", encoding="utf-8")

    # Symlink inside authorized directory pointing outside
    escape_link = allowed / "link_to_secret.txt"
    escape_link.symlink_to(secret_file)
    escape_dir_link = allowed / "link_to_outside_dir"
    escape_dir_link.symlink_to(outside)
    dangling_escape = allowed / "dangling_escape.txt"
    dangling_escape.symlink_to(outside / "new_secret.txt")

    normal_file = allowed / "lab1.py"
    normal_file.write_text("print('homework')\n", encoding="utf-8")

    roots = [allowed.resolve()]

    # 1. Unauthorized directory direct access
    with pytest.raises(HTTPException) as exc:
        local_workspace.resolve_authorized_path(str(secret_file), roots, must_exist=True)
    assert exc.value.status_code == 403

    # 2. ../ path traversal on read
    traversal_read = str(allowed / ".." / "secret_outside" / "secret.txt")
    with pytest.raises(HTTPException) as exc:
        local_workspace.resolve_authorized_path(traversal_read, roots, must_exist=True)
    assert exc.value.status_code == 403

    # 3. ../ path traversal on write
    traversal_write = str(allowed / ".." / "secret_outside" / "pwned.txt")
    with pytest.raises(HTTPException) as exc:
        local_workspace.resolve_authorized_path(traversal_write, roots, must_exist=False)
    assert exc.value.status_code == 403

    # 4. Symlink escape on read
    with pytest.raises(HTTPException) as exc:
        local_workspace.resolve_authorized_path(str(escape_link), roots, must_exist=True)
    assert exc.value.status_code == 403

    # 5. Symlink directory escape on read
    with pytest.raises(HTTPException) as exc:
        local_workspace.resolve_authorized_path(str(escape_dir_link / "secret.txt"), roots, must_exist=True)
    assert exc.value.status_code == 403

    # 6. Symlink escape & dangling symlink on write
    for bad_write in (escape_link, dangling_escape, escape_dir_link / "evil.txt"):
        with pytest.raises(HTTPException) as exc:
            local_workspace.resolve_authorized_path(str(bad_write), roots, must_exist=False)
        assert exc.value.status_code == 403

    # 7. Listing and searching must NOT expose escaping symlinks or outside secrets
    listed = local_workspace.list_workspace_files(roots, directory=str(allowed), max_depth=3)
    names = [entry["name"] for entry in listed["entries"]]
    assert "lab1.py" in names
    assert "link_to_secret.txt" not in names
    assert "link_to_outside_dir" not in names

    searched = local_workspace.search_workspace_files(roots, query="TOP_SECRET")
    assert searched["matches"] == []


@pytest.mark.asyncio
async def test_readonly_text_pdf_and_docx_parsing(tmp_path):
    hw = tmp_path / "hw_docs"
    hw.mkdir()
    code_file = hw / "solution.py"
    code_file.write_text("def fib(n):\n    return n if n <= 1 else fib(n-1) + fib(n-2)\n", encoding="utf-8")

    pdf_file = hw / "assignment.pdf"
    pdf_file.write_bytes(make_minimal_pdf("SCUT Calculus Homework Problem 1"))

    docx_file = hw / "report.docx"
    docx_file.write_bytes(make_minimal_docx("Data Structures Lab 3 Report"))

    roots = [hw.resolve()]

    # Search finds code file
    found = local_workspace.search_workspace_files(roots, query="fib")
    assert any(m["relative_path"] == "solution.py" and m["match_type"] == "content" for m in found["matches"])
    assert found["untrusted"] is True

    # Read code file
    text_res = await local_workspace.read_workspace_file(roots, str(code_file))
    assert "1: def fib(n):" in text_res["content"]
    assert text_res["untrusted"] is True

    # Read PDF via pypdf reuse
    pdf_res = await local_workspace.read_workspace_file(roots, str(pdf_file))
    assert pdf_res["format"] == "pdf"
    assert "SCUT Calculus Homework Problem 1" in pdf_res["content"]
    assert pdf_res["untrusted"] is True

    # Read DOCX via MarkItDown reuse
    docx_res = await local_workspace.read_workspace_file(roots, str(docx_file))
    assert docx_res["format"] == "docx"
    assert "Data Structures Lab 3 Report" in docx_res["content"]
    assert docx_res["untrusted"] is True


def test_hitl_write_reject_leaves_zero_disk_changes_and_approve_writes_atomically(tmp_path):
    hw = tmp_path / "cs_homework"
    hw.mkdir()
    existing = hw / "draft.md"
    existing.write_text("# Lab 1\nOld content\n", encoding="utf-8")
    new_file = hw / "sub" / "outline.md"

    with make_local_client(tmp_path) as client:
        headers = local_login(client)
        assert put_workspaces(client, headers, 0, [str(hw)]).status_code == 200

        # 1. REJECT creating a new file -> zero disk changes
        client.app.state.agent_model_factory = lambda: ScriptedToolModel(
            calls=[
                {
                    "name": "write_workspace_file",
                    "args": {
                        "path": str(new_file),
                        "content": "# Outline\nSection 1\n",
                        "summary": "生成作业提纲草稿",
                    },
                }
            ]
        )
        thread = client.post(
            "/api/agent/threads", json={}, headers={**headers, "Idempotency-Key": "t1"}
        ).json()
        run_res = client.post(
            "/api/agent/runs",
            json={"thread_id": thread["id"], "message": "帮我写一份作业提纲草稿"},
            headers={**headers, "Idempotency-Key": "r1"},
        )
        assert run_res.status_code == 200
        run = wait_run(client, run_res.json()["id"])
        assert run["data"]["status"] == "waiting_approval"

        approval = client.get("/api/agent/approvals/" + run["data"]["approval_id"]).json()
        preview = approval["data"]["workspace_preview"]
        assert preview["operation"] == "create"
        assert preview["target_path"] == str(new_file.resolve())
        assert preview["root_path"] == str(hw.resolve())
        assert "+# Outline" in preview["diff"]
        # Before approval, nothing is written
        assert not new_file.exists()

        # Verify SSE event includes workspace_preview
        events_text = client.get(f"/api/agent/runs/{run['id']}/events?after=0").text
        pending_event = next(
            json.loads(line[6:])
            for line in events_text.splitlines()
            if line.startswith("data: ") and "approval_required" in line
        )
        assert pending_event["payload"]["workspace_preview"] == preview

        # Reject -> zero disk changes
        rej = client.post(
            f"/api/agent/runs/{run['id']}/resume",
            json={
                "approval_id": approval["id"],
                "revision": approval["revision"],
                "decision": "reject",
            },
            headers={**headers, "Idempotency-Key": "rej-1"},
        )
        assert rej.status_code == 200
        done = wait_run(client, run["id"])
        assert done["data"]["status"] == "done"
        assert not new_file.exists()
        assert not new_file.parent.exists()

        # 2. APPROVE updating existing file -> diff preview accurate & file updated on disk
        client.app.state.agent_model_factory = lambda: ScriptedToolModel(
            calls=[
                {
                    "name": "write_workspace_file",
                    "args": {
                        "path": str(existing),
                        "content": "# Lab 1\nUpdated content\n",
                        "summary": "更新实验一正文",
                    },
                }
            ]
        )
        run2_res = client.post(
            "/api/agent/runs",
            json={"thread_id": thread["id"], "message": "更新 draft.md"},
            headers={**headers, "Idempotency-Key": "r2"},
        )
        run2 = wait_run(client, run2_res.json()["id"])
        assert run2["data"]["status"] == "waiting_approval"
        approval2 = client.get("/api/agent/approvals/" + run2["data"]["approval_id"]).json()
        preview2 = approval2["data"]["workspace_preview"]
        assert preview2["operation"] == "overwrite"
        assert "-Old content" in preview2["diff"]
        assert "+Updated content" in preview2["diff"]
        # Still untouched before approval
        assert existing.read_text(encoding="utf-8") == "# Lab 1\nOld content\n"

        app_res = client.post(
            f"/api/agent/runs/{run2['id']}/resume",
            json={
                "approval_id": approval2["id"],
                "revision": approval2["revision"],
                "decision": "approve",
            },
            headers={**headers, "Idempotency-Key": "app-2"},
        )
        assert app_res.status_code == 200
        done2 = wait_run(client, run2["id"])
        assert done2["data"]["status"] == "done"
        assert existing.read_text(encoding="utf-8") == "# Lab 1\nUpdated content\n"


def test_hitl_blocks_stale_file_modification_and_unauthorized_write(tmp_path):
    hw = tmp_path / "hw_toctou"
    hw.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = hw / "notes.md"
    target.write_text("v1\n", encoding="utf-8")

    with make_local_client(tmp_path) as client:
        headers = local_login(client)
        assert put_workspaces(client, headers, 0, [str(hw)]).status_code == 200

        # 1. File modified externally after approval_required -> approve must fail with 409
        client.app.state.agent_model_factory = lambda: ScriptedToolModel(
            calls=[
                {
                    "name": "write_workspace_file",
                    "args": {"path": str(target), "content": "v2-from-agent\n", "summary": "更新"},
                }
            ]
        )
        thread = client.post(
            "/api/agent/threads", json={}, headers={**headers, "Idempotency-Key": "t-toctou"}
        ).json()
        run = wait_run(
            client,
            client.post(
                "/api/agent/runs",
                json={"thread_id": thread["id"], "message": "改 notes.md"},
                headers={**headers, "Idempotency-Key": "r-toctou"},
            ).json()["id"],
        )
        assert run["data"]["status"] == "waiting_approval"
        approval = client.get("/api/agent/approvals/" + run["data"]["approval_id"]).json()

        # Simulate user editing the file externally before clicking approve
        target.write_text("v1-edited-by-user\n", encoding="utf-8")

        stale_approve = client.post(
            f"/api/agent/runs/{run['id']}/resume",
            json={
                "approval_id": approval["id"],
                "revision": approval["revision"],
                "decision": "approve",
            },
            headers={**headers, "Idempotency-Key": "approve-stale"},
        )
        assert stale_approve.status_code == 409
        assert target.read_text(encoding="utf-8") == "v1-edited-by-user\n"

        # Reject to clear the thread
        assert client.post(
            f"/api/agent/runs/{run['id']}/resume",
            json={
                "approval_id": approval["id"],
                "revision": approval["revision"],
                "decision": "reject",
            },
            headers={**headers, "Idempotency-Key": "reject-stale"},
        ).status_code == 200
        assert wait_run(client, run["id"])["data"]["status"] == "done"

        # 2. Attempted write outside authorized directory -> preview error, approve blocked, zero disk write
        evil_target = outside / "escape.md"
        client.app.state.agent_model_factory = lambda: ScriptedToolModel(
            calls=[
                {
                    "name": "write_workspace_file",
                    "args": {"path": str(evil_target), "content": "hacked\n", "summary": "越权写入"},
                }
            ]
        )
        run2 = wait_run(
            client,
            client.post(
                "/api/agent/runs",
                json={"thread_id": thread["id"], "message": "写外面文件"},
                headers={**headers, "Idempotency-Key": "r-evil"},
            ).json()["id"],
        )
        assert run2["data"]["status"] == "waiting_approval"
        approval2 = client.get("/api/agent/approvals/" + run2["data"]["approval_id"]).json()
        assert "workspace_preview" not in approval2["data"]
        assert "workspace_preview_error" in approval2["data"]
        blocked = client.post(
            f"/api/agent/runs/{run2['id']}/resume",
            json={
                "approval_id": approval2["id"],
                "revision": approval2["revision"],
                "decision": "approve",
            },
            headers={**headers, "Idempotency-Key": "approve-evil"},
        )
        assert blocked.status_code == 409
        assert not evil_target.exists()
