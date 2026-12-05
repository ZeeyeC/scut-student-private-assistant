"""Tests for Task 3A Swift <-> FastAPI campus browser bridge endpoints."""

import base64
import json

import httpx

from app.browser_bridge import BrowserBridgeClient
from tests.test_foundation import make_client, register_login
from tests.test_local_mode import headers, local_client


def _make_mock_transport(expected_token: str, received: list[dict]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("x-campus-bridge-token") != expected_token:
            return httpx.Response(401, json={"ok": False, "error": "unauthorized"})

        payload = json.loads(request.content.decode("utf-8")) if request.content else None
        received.append(
            {
                "method": request.method,
                "url": str(request.url),
                "path": request.url.path,
                "params": dict(request.url.params),
                "body": payload,
            }
        )

        if request.method == "POST" and request.url.path == "/bridge/browser/open":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "current_url": payload["url"],
                    "title": "华南理工大学统一身份认证",
                },
            )
        if request.method == "GET" and request.url.path == "/bridge/browser/cookies":
            return httpx.Response(
                200,
                json={
                    "cookies": [
                        {
                            "name": "CASTGC",
                            "value": "TGT-demo-1",
                            "domain": ".scut.edu.cn",
                            "path": "/",
                            "expires": 1790000000,
                        }
                    ]
                },
            )
        if request.method == "POST" and request.url.path == "/bridge/browser/eval_js":
            return httpx.Response(
                200,
                json={"ok": True, "result": {"courses": 5}, "error": None},
            )
        if request.method == "GET" and request.url.path == "/bridge/browser/screenshot":
            fmt = request.url.params.get("format", "png")
            mime = "image/jpeg" if fmt == "jpeg" else "image/png"
            sample = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")
            return httpx.Response(
                200,
                json={"ok": True, "mime_type": mime, "image_base64": sample},
            )
        return httpx.Response(404, json={"ok": False, "error": "not found"})

    return httpx.MockTransport(handler)


def _enter_local_session(client) -> dict[str, str]:
    h = headers(client)
    assert client.post("/api/local/session", json={}, headers=h).status_code == 204
    return h


def test_browser_bridge_full_contract_and_validation(tmp_path):
    token = "a" * 64
    bridge_url = "http://127.0.0.1:54321"
    received: list[dict] = []

    with local_client(tmp_path) as c:
        c.app.state.browser_bridge._transport = _make_mock_transport(token, received)

        # Unauthenticated callers cannot access bridge endpoints
        assert c.get("/api/local/browser-bridge/status").status_code == 401
        assert c.get("/bridge/browser/cookies?domain=scut.edu.cn").status_code == 401

        h = _enter_local_session(c)
        assert c.get("/api/local/browser-bridge/status").json() == {"connected": False}

        # Calling bridge before Swift registers returns 503
        assert (
            c.post(
                "/bridge/browser/open",
                json={"url": "https://jw.scut.edu.cn"},
                headers=h,
            ).status_code
            == 503
        )

        # Reject non-loopback registration or malformed token
        assert (
            c.post(
                "/api/local/browser-bridge/register",
                json={"url": "http://example.com:9000", "token": token},
                headers=h,
            ).status_code
            == 422
        )
        assert (
            c.post(
                "/api/local/browser-bridge/register",
                json={"url": bridge_url, "token": "short"},
                headers=h,
            ).status_code
            == 422
        )
        # Missing CSRF rejected
        assert (
            c.post(
                "/api/local/browser-bridge/register",
                json={"url": bridge_url, "token": token},
            ).status_code
            == 403
        )

        # Valid registration
        reg = c.post(
            "/api/local/browser-bridge/register",
            json={"url": bridge_url, "token": token},
            headers=h,
        )
        assert reg.status_code == 200
        assert reg.json() == {"connected": True}
        assert c.get("/api/local/browser-bridge/status").json() == {"connected": True}

        # 1. POST /bridge/browser/open
        opened = c.post(
            "/bridge/browser/open",
            json={"url": "https://sso.scut.edu.cn/cas/login"},
            headers=h,
        )
        assert opened.status_code == 200
        assert opened.json() == {
            "ok": True,
            "current_url": "https://sso.scut.edu.cn/cas/login",
            "title": "华南理工大学统一身份认证",
        }
        # Unsafe URLs rejected at validation boundary
        assert (
            c.post(
                "/bridge/browser/open",
                json={"url": "javascript:alert(1)"},
                headers=h,
            ).status_code
            == 422
        )
        assert (
            c.post(
                "/bridge/browser/open",
                json={"url": "file:///etc/passwd"},
                headers=h,
            ).status_code
            == 422
        )

        # 2. GET /bridge/browser/cookies?domain=scut.edu.cn
        cookies = c.get("/bridge/browser/cookies?domain=scut.edu.cn")
        assert cookies.status_code == 200
        assert cookies.json() == {
            "cookies": [
                {
                    "name": "CASTGC",
                    "value": "TGT-demo-1",
                    "domain": ".scut.edu.cn",
                    "path": "/",
                    "expires": 1790000000,
                }
            ]
        }
        assert (
            c.get("/bridge/browser/cookies?domain=bad%20domain").status_code == 422
        )

        # 3. POST /bridge/browser/eval_js
        evaluated = c.post(
            "/bridge/browser/eval_js",
            json={"script": "(() => ({ courses: 5 }))()"},
            headers=h,
        )
        assert evaluated.status_code == 200
        assert evaluated.json() == {
            "ok": True,
            "result": {"courses": 5},
            "error": None,
        }

        # 4. GET /bridge/browser/screenshot
        shot = c.get("/bridge/browser/screenshot")
        assert shot.status_code == 200
        shot_body = shot.json()
        assert shot_body["ok"] is True
        assert shot_body["mime_type"] == "image/png"
        assert base64.b64decode(shot_body["image_base64"]).startswith(b"\x89PNG")

        # Stale token from Swift clears bridge registration and returns 503
        c.app.state.browser_bridge._transport = _make_mock_transport("b" * 64, received)
        if c.app.state.browser_bridge._client is not None:
            c.app.state.browser_bridge._client = None
        stale = c.get("/bridge/browser/cookies?domain=scut.edu.cn")
        assert stale.status_code == 503
        assert c.get("/api/local/browser-bridge/status").json() == {"connected": False}

        # Healthz advertises the new capabilities without legacy WXT bridge
        health = c.get("/api/healthz").json()
        assert "campus-browser-bridge-v1" in health["capabilities"]
        assert "timetable-ics-v1" in health["capabilities"]
        assert "desktop-import-bridge-v1" not in health["capabilities"]

        assert len(received) == 4


def test_browser_bridge_not_mounted_in_shared_mode(tmp_path):
    with make_client(tmp_path) as c:
        h = register_login(c)
        assert c.get("/api/local/browser-bridge/status").status_code == 404
        assert c.get("/bridge/browser/cookies?domain=scut.edu.cn").status_code == 404
        assert (
            c.post(
                "/bridge/browser/open",
                json={"url": "https://jw.scut.edu.cn"},
                headers=h,
            ).status_code
            in (404, 405)
        )


async def test_browser_bridge_client_direct_methods():
    token = "c" * 64
    received: list[dict] = []
    client = BrowserBridgeClient(transport=_make_mock_transport(token, received))
    client.register("http://127.0.0.1:55555", token)
    try:
        res = await client.open_url("https://jw.scut.edu.cn")
        assert res["ok"] is True
        cookies = await client.get_cookies(".SCUT.EDU.CN")
        assert cookies["cookies"][0]["name"] == "CASTGC"
        js = await client.eval_js("document.title")
        assert js["result"] == {"courses": 5}
        shot = await client.screenshot("jpeg")
        assert shot["mime_type"] == "image/jpeg"
    finally:
        await client.close()
