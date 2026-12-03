"""Private owner-specific search preferences outside SQLite and backup archives."""

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import HTTPException
from pydantic import AfterValidator, SecretStr

from app.contracts import StrictModel
from app.db import Resource
from app.search_providers import PROVIDER_KEYS
from app.store import digest


def validate_api_key(value: SecretStr) -> SecretStr:
    key = value.get_secret_value().strip()
    if not 1 <= len(key) <= 4096 or any(not 33 <= ord(char) <= 126 for char in key):
        raise ValueError("检索密钥须为不含空白的有效文本")
    return SecretStr(key)


ApiKey = Annotated[SecretStr, AfterValidator(validate_api_key)]


class SearchKeys(StrictModel):
    bocha: ApiKey | None = None
    tavily: ApiKey | None = None
    exa: ApiKey | None = None


class SearchWrite(StrictModel):
    enabled: bool
    keys: SearchKeys | None = None

    def changes(self):
        if self.keys is None:
            return {}
        return {
            name: secret.get_secret_value() if secret is not None else None
            for name, secret in self.keys.model_dump(exclude_unset=True).items()
        }

    def receipt_payload(self):
        return {
            "enabled": self.enabled,
            "keys": {
                name: digest(secret) if secret is not None else None
                for name, secret in self.changes().items()
            },
        }


@dataclass(frozen=True)
class SearchSettings:
    enabled: bool = True
    keys: dict[str, str] = field(default_factory=dict, repr=False)

    def status(self):
        return {
            "enabled": self.enabled,
            "providers": [
                {"provider": "bocha", "configured": "bocha" in self.keys},
                {"provider": "tavily", "configured": "tavily" in self.keys},
                {"provider": "exa_key", "configured": "exa" in self.keys},
                {"provider": "exa_public", "configured": True},
            ],
        }


def private_path(config, owner):
    directory = Path(config.agent_db_path).resolve().parent / ".connector-secrets"
    path = directory / f"{UUID(owner)}.search.json"
    if directory.is_symlink() or path.is_symlink():
        raise HTTPException(422, "凭据路径不能是符号链接")
    return path


async def preferences(db, owner, create=False):
    ident = str(uuid5(NAMESPACE_URL, "assistant-integrations:" + owner))
    resource = await db.get(Resource, ident)
    if resource is None and create:
        resource = Resource(
            id=ident,
            owner_id=owner,
            kind="integration_settings",
            data={"semantic_enabled": False},
        )
        db.add(resource)
        await db.flush()
    return resource


def _read_keys(path, revision):
    if revision is None:
        return {}
    try:
        versions = json.loads(path.read_text(encoding="utf-8"))
        keys = versions.get(revision, {})
        if not isinstance(keys, dict):
            raise ValueError()
        checked = {
            name: validate_api_key(SecretStr(value)).get_secret_value()
            for name, value in keys.items()
            if name in PROVIDER_KEYS and isinstance(value, str)
        }
        if checked != keys:
            raise ValueError()
        return checked
    except FileNotFoundError:
        # Portable backups preserve the search switch; API keys are device-local.
        return {}
    except (OSError, ValueError, TypeError, AttributeError):
        raise HTTPException(500, "无法读取联网搜索设置") from None


def _write_keys(path, versions):
    try:
        if not versions:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as file:
            temporary = Path(file.name)
            try:
                json.dump(versions, file)
                file.close()
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
    except OSError:
        raise HTTPException(500, "无法保存联网搜索设置") from None


async def read(db, config, owner):
    resource = await preferences(db, owner)
    data = resource.data if resource else {}
    return SearchSettings(
        enabled=data.get("search_enabled", True),
        keys=_read_keys(private_path(config, owner), data.get("search_key_revision")),
    )


async def update(db, config, owner, body: SearchWrite):
    resource = await preferences(db, owner, create=True)
    path = private_path(config, owner)
    previous_revision = resource.data.get("search_key_revision")
    previous_keys = _read_keys(path, previous_revision)
    keys = {**previous_keys}
    for name, key in body.changes().items():
        if key is None:
            keys.pop(name, None)
        else:
            keys[name] = key
    next_revision = previous_revision
    if keys != previous_keys:
        # Keep the currently referenced keys until the database commits the
        # new revision. A failed transaction leaves its original keys usable.
        versions = {previous_revision: previous_keys} if previous_keys else {}
        next_revision = uuid4().hex if keys else None
        if next_revision:
            versions[next_revision] = keys
        _write_keys(path, versions)
    resource.data = {
        **resource.data,
        "search_enabled": body.enabled,
        "search_key_revision": next_revision,
    }
    resource.revision += 1
    return SearchSettings(enabled=body.enabled, keys=keys)


async def prune_old_keys(db, config, owner):
    resource = await preferences(db, owner)
    revision = resource.data.get("search_key_revision") if resource else None
    path = private_path(config, owner)
    keys = _read_keys(path, revision)
    _write_keys(path, {revision: keys} if keys else {})
