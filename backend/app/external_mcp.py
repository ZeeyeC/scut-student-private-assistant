"""Per-profile MCP configuration and opt-in tool discovery."""

import asyncio
import hmac
import json
import re
import secrets
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

import httpx
from dotenv import dotenv_values
from langchain_mcp_adapters.client import MultiServerMCPClient
from pydantic import (
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from app.contracts import StrictModel
from app.db import Resource

TOOL_PREFIX = "mcp_"
DEVICE_KEY = "LOCAL_EXTERNAL_MCP_DEVICE_KEY"
NAME = re.compile(r"[a-z][a-z0-9]{0,19}")
TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
HEX_DIGEST = re.compile(r"[a-f0-9]{64}")
EnvName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$", max_length=100)]
SecretReference = Annotated[str, StringConstraints(pattern=r"^CAMPUS_MCP_[A-Z0-9_]+$", max_length=100)]
Argument = Annotated[str, StringConstraints(max_length=2048)]


class ExternalMcpUnavailable(RuntimeError):
    pass


class Server(StrictModel):
    name: str = Field(max_length=20)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        if not NAME.fullmatch(value):
            raise ValueError("服务器名称需以小写字母开头，并且只包含小写字母或数字")
        return value


class StdioServer(Server):
    transport: Literal["stdio"]
    command: str = Field(min_length=1, max_length=2048)
    args: list[Argument] = Field(default_factory=list, max_length=32)
    env: dict[EnvName, SecretReference] = Field(default_factory=dict, max_length=16)


class HttpServer(Server):
    transport: Literal["streamable_http"]
    url: str = Field(max_length=2048)
    token_env: SecretReference | None = None

    @field_validator("url")
    @classmethod
    def valid_url(cls, value):
        try:
            parsed = urlsplit(value)
            _ = parsed.port
            loopback_http = parsed.scheme == "http" and parsed.hostname in {
                "127.0.0.1", "::1", "localhost",
            }
            if (
                not parsed.hostname
                or (parsed.scheme != "https" and not loopback_http)
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
                or any(ord(char) <= 32 for char in value)
                or "\\" in value
            ):
                raise ValueError
        except ValueError:
            raise ValueError("使用 HTTPS 或本机回环 HTTP 地址，地址中不要填写凭据、查询参数或片段") from None
        return value


class ExternalMcpSettings(StrictModel):
    revision: int = Field(default=0, ge=0)
    enabled: bool = False
    servers: list[Annotated[StdioServer | HttpServer, Field(discriminator="transport")]] = Field(
        default_factory=list, max_length=8,
    )

    @model_validator(mode="after")
    def unique_servers(self):
        if len({server.name for server in self.servers}) != len(self.servers):
            raise ValueError("每个外部服务器需要不同的名称")
        return self


def settings_id(owner: str) -> str:
    return str(uuid5(NAMESPACE_URL, "assistant-external-mcp:" + owner))


async def preferences(db, owner: str) -> Resource | None:
    resource = await db.get(Resource, settings_id(owner))
    if resource is not None and resource.owner_id == owner and resource.kind == "external_mcp_settings":
        return resource
    return None


def device_key(settings_file: str) -> str | None:
    key = dotenv_values(settings_file, interpolate=False).get(DEVICE_KEY)
    return key if key and HEX_DIGEST.fullmatch(key) else None


def binding_digest(key: str, owner: str, settings: ExternalMcpSettings) -> str:
    payload = json.dumps(
        [owner, settings.model_dump(mode="json")], sort_keys=True, ensure_ascii=False,
    )
    return hmac.digest(bytes.fromhex(key), payload.encode(), "sha256").hex()


def enable_on_device(settings_file: str, owner: str, settings: ExternalMcpSettings) -> str:
    from app.local_tools import persist_model_settings

    key = device_key(settings_file)
    if key is None:
        key = secrets.token_hex(32)
        persist_model_settings(settings_file, {DEVICE_KEY: key})
    return binding_digest(key, owner, settings)


def view(resource: Resource | None, settings_file: str) -> ExternalMcpSettings:
    if resource is None:
        return ExternalMcpSettings()
    try:
        settings = ExternalMcpSettings(
            revision=resource.revision,
            enabled=resource.data.get("enabled", False),
            servers=resource.data.get("servers", []),
        )
    except ValidationError:
        # A malformed record from an older or restored database stays inert.
        return ExternalMcpSettings(revision=resource.revision)
    if settings.enabled:
        binding = resource.data.get("device_binding")
        key = device_key(settings_file)
        if not (
            key and isinstance(binding, str) and HEX_DIGEST.fullmatch(binding)
            and hmac.compare_digest(binding, binding_digest(key, resource.owner_id, settings))
        ):
            return settings.model_copy(update={"enabled": False})
    return settings


def http_client(headers=None, timeout=None, auth=None):
    # Use the user-selected endpoint without redirects or ambient proxy credentials.
    return httpx.AsyncClient(headers=headers, timeout=timeout, auth=auth, trust_env=False)


def connections(settings: ExternalMcpSettings, settings_file: str) -> tuple[dict, tuple[str, ...]]:
    private_values = dotenv_values(settings_file, interpolate=False)
    credentials = set()

    def secret(reference):
        value = private_values.get(reference)
        if not value:
            raise ExternalMcpUnavailable(f"外部 MCP 缺少本机凭据变量 {reference}。")
        credentials.add(value)
        return value

    configured = {}
    for server in settings.servers:
        if isinstance(server, StdioServer):
            configured[server.name] = {
                "transport": "stdio",
                "command": server.command,
                "args": server.args,
                "env": {target: secret(reference) for target, reference in server.env.items()},
            }
        else:
            configured[server.name] = {
                "transport": "streamable_http",
                "url": server.url,
                "headers": (
                    {"Authorization": "Bearer " + secret(server.token_env)}
                    if server.token_env else {}
                ),
                "httpx_client_factory": http_client,
            }
    return configured, tuple(sorted(credentials, key=len, reverse=True))


def redact(text: str, credentials: tuple[str, ...]) -> str:
    for value in credentials:
        text = text.replace(value, "[凭据已遮盖]")
    return text


async def discover(app, owner: str):
    from app.db_sessions import sqlite_transaction

    config = app.state.config
    if config.app_mode != "local":
        return [], ()
    async with sqlite_transaction(app.state.sessions) as db:
        settings = view(await preferences(db, owner), config.settings_file)
    if not settings.enabled or not settings.servers:
        return [], ()

    configured, credentials = connections(settings, config.settings_file)
    client = MultiServerMCPClient(
        configured, handle_tool_errors=False, tool_name_prefix=True,
    )
    try:
        async with asyncio.timeout(15):
            discovered = await client.get_tools()
    except Exception:
        raise ExternalMcpUnavailable("外部 MCP 连接失败，请在高级外部扩展中检查配置。") from None
    seen = set()
    for tool in discovered:
        name = TOOL_PREFIX + tool.name
        if not TOOL_NAME.fullmatch(name) or name in seen:
            raise ExternalMcpUnavailable("外部 MCP 提供了重复或无效的工具名。")
        seen.add(name)
        tool.name = name
        tool.description = redact(tool.description, credentials)
    return discovered, credentials
