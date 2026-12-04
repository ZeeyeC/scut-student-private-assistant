"""Local loopback bridge between FastAPI and the macOS embedded WKWebView campus browser."""

from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field, field_validator

from app.contracts import StrictModel

_DOMAIN_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)


class BrowserBridgeError(RuntimeError):
    """Structured error from the native campus browser bridge."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def validate_bridge_endpoint(url: str) -> str:
    parts = urlsplit(url.strip())
    if (
        parts.scheme != "http"
        or parts.hostname != "127.0.0.1"
        or parts.port is None
        or not (1024 <= parts.port <= 65535)
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or parts.path not in ("", "/")
    ):
        raise ValueError("校园浏览器桥接地址仅允许本机 127.0.0.1 高位端口")
    return f"http://127.0.0.1:{parts.port}"


def validate_browser_url(url: str) -> str:
    cleaned = url.strip()
    parts = urlsplit(cleaned)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
    ):
        raise ValueError("仅支持有效的 http/https 网页地址，且不允许内嵌账号密码")
    return cleaned


def validate_cookie_domain(domain: str) -> str:
    cleaned = domain.strip().lstrip(".").lower()
    if not cleaned or len(cleaned) > 253 or not _DOMAIN_RE.match(cleaned):
        raise ValueError("域名格式无效")
    return cleaned


class BridgeRegisterRequest(StrictModel):
    url: str = Field(min_length=1, max_length=128)
    token: str = Field(pattern=r"^[a-f0-9]{64}$")

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        return validate_bridge_endpoint(value)


class BrowserOpenRequest(StrictModel):
    url: str = Field(min_length=1, max_length=4096)

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        return validate_browser_url(value)


class BrowserEvalJSRequest(StrictModel):
    script: str = Field(min_length=1, max_length=262144)


class BrowserBridgeClient:
    """In-memory client for forwarding local browser bridge calls to Swift."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base_url: str | None = None
        self._token: str | None = None
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    @property
    def connected(self) -> bool:
        return bool(self._base_url and self._token)

    def register(self, url: str, token: str) -> None:
        normalized_url = validate_bridge_endpoint(url)
        if not re.fullmatch(r"[a-f0-9]{64}", token):
            raise ValueError("桥接令牌格式无效")
        self._base_url = normalized_url
        self._token = token

    def clear(self) -> None:
        self._base_url = None
        self._token = None

    def _http_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                transport=self._transport,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        if not self._base_url or not self._token:
            raise BrowserBridgeError(503, "校园浏览器桥接未连接，请先打开桌面客户端。")
        try:
            response = await self._http_client().request(
                method,
                f"{self._base_url}{path}",
                params=params,
                json=json_body,
                headers={"X-Campus-Bridge-Token": self._token},
                timeout=timeout,
            )
        except httpx.HTTPError as exc:
            raise BrowserBridgeError(
                503, "无法连接桌面端校园浏览器桥接，请确认桌面客户端仍在运行。"
            ) from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise BrowserBridgeError(502, "桌面端校园浏览器桥接返回了无效响应。") from exc

        if not isinstance(payload, dict):
            raise BrowserBridgeError(502, "桌面端校园浏览器桥接返回格式异常。")

        if response.status_code in (401, 403):
            self.clear()
            raise BrowserBridgeError(503, "校园浏览器桥接会话已失效，请重新连接桌面端。")
        if response.status_code >= 400:
            detail = payload.get("error") or payload.get("detail") or "校园浏览器桥接请求失败"
            status = response.status_code if 400 <= response.status_code < 500 else 502
            raise BrowserBridgeError(status, str(detail))
        return payload

    async def open_url(self, url: str) -> dict[str, Any]:
        clean_url = validate_browser_url(url)
        return await self._request(
            "POST",
            "/bridge/browser/open",
            json_body={"url": clean_url},
            timeout=35.0,
        )

    async def get_cookies(self, domain: str) -> dict[str, Any]:
        clean_domain = validate_cookie_domain(domain)
        return await self._request(
            "GET",
            "/bridge/browser/cookies",
            params={"domain": clean_domain},
            timeout=15.0,
        )

    async def eval_js(self, script: str) -> dict[str, Any]:
        if not script or len(script) > 262144:
            raise ValueError("脚本内容不能为空且不能超过 256 KB")
        return await self._request(
            "POST",
            "/bridge/browser/eval_js",
            json_body={"script": script},
            timeout=30.0,
        )

    async def screenshot(self, fmt: Literal["png", "jpeg"] = "png") -> dict[str, Any]:
        return await self._request(
            "GET",
            "/bridge/browser/screenshot",
            params={"format": fmt},
            timeout=20.0,
        )


def local_browser_bridge_router(client: BrowserBridgeClient, current_user):
    router = APIRouter(
        prefix="/api/local/browser-bridge", dependencies=[Depends(current_user)]
    )

    @router.post("/register")
    async def register_bridge(body: BridgeRegisterRequest):
        client.register(body.url, body.token)
        return {"connected": True}

    @router.get("/status")
    async def bridge_status():
        return {"connected": client.connected}

    return router


def browser_bridge_router(client: BrowserBridgeClient, current_user):
    router = APIRouter(
        prefix="/bridge/browser", dependencies=[Depends(current_user)]
    )

    @router.post("/open")
    async def open_browser(body: BrowserOpenRequest):
        try:
            return await client.open_url(body.url)
        except BrowserBridgeError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc

    @router.get("/cookies")
    async def get_browser_cookies(domain: str = Query(..., min_length=1, max_length=255)):
        try:
            clean_domain = validate_cookie_domain(domain)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            return await client.get_cookies(clean_domain)
        except BrowserBridgeError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc

    @router.post("/eval_js")
    async def eval_browser_js(body: BrowserEvalJSRequest):
        try:
            return await client.eval_js(body.script)
        except BrowserBridgeError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc

    @router.get("/screenshot")
    async def browser_screenshot(
        format: Literal["png", "jpeg"] = Query(default="png"),
    ):
        try:
            return await client.screenshot(format)
        except BrowserBridgeError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc

    return router
