"""Upgrade coverage for profiles created with the former Zotero connector."""

from base64 import b64decode
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest

from app.config import Config
from app.db import Resource
from app.launcher import desktop_config
from tests.test_knowledge import upload
from tests.test_local_mode import headers, local_client


@pytest.mark.parametrize("project,filename", [(True, ".env"), (False, "model.env")])
def test_configuration_ignores_retired_keys(tmp_path, project, filename):
    settings = tmp_path / filename
    settings.write_text(
        "text_model=kept-model\n"
        "zotero_enabled=true\n"
        "zotero_mcp_url=https://connector.invalid/mcp\n"
    )
    for config in (Config(_env_file=settings), desktop_config(tmp_path, tmp_path, project=project)):
        assert config.text_model == "kept-model"
        assert all(not key.startswith("zotero_") for key in config.model_dump())


def test_upgrade_and_delete_old_profile_credentials(tmp_path):
    with local_client(tmp_path) as client:
        assert client.post("/api/local/session", json={}, headers=headers(client)).status_code == 204
        owner = client.get("/api/me").json()["id"]
        record_id = str(uuid5(NAMESPACE_URL, f"zotero-settings:{owner}"))

        async def seed_old_settings():
            async with client.app.state.sessions() as db:
                db.add(Resource(
                    id=record_id,
                    kind="zotero_settings",
                    owner_id=owner,
                    revision=4,
                    data={"enabled": True, "mode": "remote", "endpoint": "https://connector.invalid/mcp"},
                ))
                await db.commit()

        client.portal.call(seed_old_settings)

    secrets = tmp_path / ".connector-secrets"
    secrets.mkdir()
    credentials = secrets / f"{owner}.json"
    credentials.write_text('{"zotero_token": "private-fixture-token"}')
    other = secrets / f"{uuid4()}.json"
    other.write_text("other profile")

    with local_client(tmp_path) as client:
        h = headers(client)
        assert client.post("/api/local/session", json={}, headers=h).status_code == 204
        assert client.get("/api/me").json()["id"] == owner
        assert client.get("/api/healthz").status_code == 200
        assert not any(path.startswith("/api/zotero/") for path in client.app.openapi()["paths"])
        tools = client.get("/api/agent/tools")
        assert tools.status_code == 200
        assert all("zotero" not in name for name in tools.json()["tools"])

        export = client.get("/api/data-export")
        assert export.status_code == 200
        assert "private-fixture-token" not in export.text
        old = next(record for record in export.json()["resources"] if record["id"] == record_id)
        assert old["revision"] == 4
        assert credentials.is_file()
        result = client.post(
            "/api/data-delete", headers={**h, "Idempotency-Key": "clear"},
            json={"confirmation": "删除我的所有数据"},
        )
        assert result.status_code == 200
        assert not credentials.exists()
        assert other.read_text() == "other profile"
        assert record_id not in client.get("/api/data-export").text


@pytest.mark.parametrize("link_directory", [True, False])
def test_legacy_credentials_cleanup_rejects_symlinks(tmp_path, link_directory):
    with local_client(tmp_path) as client:
        h = headers(client)
        assert client.post("/api/local/session", json={}, headers=h).status_code == 204
        owner = client.get("/api/me").json()["id"]
        content = "课程笔记：保留资料原件。".encode()
        document = upload(client, h, name="notes.md", raw=content)
        assert document.status_code == 200
        source_url = f"/api/knowledge/sources/{document.json()['id']}"
        source = client.get(source_url).json()
        secrets = tmp_path / ".connector-secrets"
        separate_directory = tmp_path / "unrelated"
        separate_directory.mkdir()
        protected = separate_directory / f"{owner}.json"
        protected.write_text("keep")
        if link_directory:
            secrets.symlink_to(separate_directory, target_is_directory=True)
        else:
            secrets.mkdir()
            (secrets / protected.name).symlink_to(protected)
        result = client.post(
            "/api/data-delete", headers={**h, "Idempotency-Key": "clear"},
            json={"confirmation": "删除我的所有数据"},
        )
        assert result.status_code == 422
        assert protected.read_text() == "keep"
        assert client.get(source_url).json() == source
        exported = client.get("/api/data-export").json()["knowledge_files_base64"]
        assert b64decode(exported[source["data"]["storage_name"]]) == content
