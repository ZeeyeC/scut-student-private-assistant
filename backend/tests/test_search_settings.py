from uuid import NAMESPACE_URL, uuid5

import pytest

from app.config import Config
from app.db import Resource
from app.launcher import desktop_config
from tests.test_foundation import make_client, register_login


@pytest.mark.parametrize(
    ("project", "filename"), [(True, ".env"), (False, "model.env")]
)
def test_legacy_search_configuration_is_ignored(tmp_path, project, filename):
    path = tmp_path / filename
    path.write_text(
        "SEARCH_ENDPOINT=https://old.invalid\nSEARXNG_URL=https://old.invalid\nTEXT_MODEL=kept\n"
    )
    for config in (
        Config(_env_file=path),
        desktop_config(tmp_path, tmp_path, project=project),
    ):
        assert config.text_model == "kept"
        assert "search_endpoint" not in config.model_dump()


def test_search_keys_are_owner_scoped_and_absent_from_api_export(tmp_path):
    key = "fixture-provider-key-60438"
    with make_client(tmp_path) as client:
        alice = register_login(client)
        owner = client.get("/api/me").json()["id"]

        async def seed_legacy_settings():
            async with client.app.state.sessions() as db:
                db.add(
                    Resource(
                        id=str(uuid5(NAMESPACE_URL, "assistant-integrations:" + owner)),
                        kind="integration_settings",
                        owner_id=owner,
                        data={
                            "search_endpoint": "https://old.invalid",
                            "searxng_enabled": True,
                        },
                    )
                )
                await db.commit()

        client.portal.call(seed_legacy_settings)
        original = client.get("/api/integrations").json()["search"]
        assert original["enabled"] is True
        assert original["providers"] == [
            {"provider": "bocha", "configured": False},
            {"provider": "tavily", "configured": False},
            {"provider": "exa_key", "configured": False},
            {"provider": "exa_public", "configured": True},
        ]
        body = {"enabled": False, "keys": {"exa": key}}
        saved = client.put(
            "/api/integrations/search",
            json=body,
            headers={**alice, "Idempotency-Key": "save"},
        )
        assert saved.status_code == 200
        assert saved.json()["enabled"] is False and key not in saved.text
        assert {"provider": "exa_key", "configured": True} in saved.json()["providers"]
        assert (
            client.put(
                "/api/integrations/search",
                json=body,
                headers={**alice, "Idempotency-Key": "save"},
            ).json()
            == saved.json()
        )
        different = client.put(
            "/api/integrations/search",
            json={"enabled": False, "keys": {"exa": "different-fixture-key"}},
            headers={**alice, "Idempotency-Key": "save"},
        )
        assert different.status_code == 409 and key not in different.text
        assert key not in client.get("/api/data-export").text
        assert key.encode() not in (tmp_path / "test.db").read_bytes()
        invalid = client.put(
            "/api/integrations/search",
            json={"enabled": True, "keys": {"exa": [key]}},
            headers={**alice, "Idempotency-Key": "invalid"},
        )
        assert invalid.status_code == 422 and key not in invalid.text
        status = client.get("/api/integrations").json()["search"]
        assert status == saved.json()
        cleared = client.put(
            "/api/integrations/search",
            json={"enabled": True, "keys": {"exa": None}},
            headers={**alice, "Idempotency-Key": "remove"},
        )
        assert cleared.status_code == 200
        assert {"provider": "exa_key", "configured": False} in cleared.json()[
            "providers"
        ]
        register_login(client, "bob@example.com")
        assert client.get("/api/integrations").json()["search"] == original


def test_disabled_setting_restores_without_private_key(tmp_path):
    from app.backup import backup, restore

    key = "fixture-backup-private-key"
    original = tmp_path / "original"
    archive = tmp_path / "backup.zip"
    with make_client(original) as client:
        headers = register_login(client)
        saved = client.put(
            "/api/integrations/search",
            json={"enabled": False, "keys": {"exa": key}},
            headers={**headers, "Idempotency-Key": "save"},
        )
        assert saved.status_code == 200
        assert (
            client.post(
                "/api/research/search", json={"query": "terms"}, headers=headers
            ).status_code
            == 409
        )
    backup(original / "test.db", original / "agent.db", original / "uploads", archive)

    restored = tmp_path / "restored"
    restore(archive, restored)
    (restored / "campus.db").rename(restored / "test.db")
    assert not (restored / ".connector-secrets").exists()

    with make_client(restored) as client:
        csrf = client.get("/api/csrf").json()["csrf_token"]
        login = client.post(
            "/api/auth/login",
            data={"username": "alice@example.com", "password": "Student!Password2026"},
            headers={"X-CSRF-Token": csrf, "Origin": "http://testserver"},
        )
        assert login.status_code == 204
        status = client.get("/api/integrations").json()["search"]
        assert status["enabled"] is False
        assert {"provider": "exa_key", "configured": False} in status["providers"]


def test_owner_data_deletion_removes_private_search_keys(tmp_path):
    key = "fixture-delete-private-key"
    with make_client(tmp_path) as client:
        headers = register_login(client)
        owner = client.get("/api/me").json()["id"]
        path = tmp_path / ".connector-secrets" / f"{owner}.search.json"
        saved = client.put(
            "/api/integrations/search",
            json={"enabled": True, "keys": {"bocha": key}},
            headers={**headers, "Idempotency-Key": "save"},
        )
        assert saved.status_code == 200 and path.is_file()
        assert path.stat().st_mode & 0o777 == 0o600
        deleted = client.post(
            "/api/data-delete",
            json={"confirmation": "删除我的所有数据"},
            headers={**headers, "Idempotency-Key": "delete"},
        )
        assert deleted.status_code == 200
        assert not path.exists()
        assert {"provider": "bocha", "configured": False} in client.get(
            "/api/integrations"
        ).json()["search"]["providers"]
