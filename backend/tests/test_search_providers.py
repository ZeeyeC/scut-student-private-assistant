import json

import httpx
import pytest

from app import search_providers as search


@pytest.mark.parametrize(
    (
        "adapter",
        "host",
        "credential_header",
        "credential",
        "site_field",
        "count_field",
        "payload",
    ),
    [
        (
            search.BochaProvider,
            "api.bocha.cn",
            "authorization",
            "Bearer fixture-key",
            "include",
            "count",
            {
                "code": 200,
                "data": {
                    "webPages": {
                        "value": [
                            {
                                "name": "Public Page",
                                "url": "https://www.example.com/post",
                                "summary": "Evidence",
                            }
                        ]
                    }
                },
            },
        ),
        (
            search.TavilyProvider,
            "api.tavily.com",
            "authorization",
            "Bearer fixture-key",
            "include_domains",
            "max_results",
            {
                "results": [
                    {
                        "title": "Public Page",
                        "url": "https://www.example.com/post",
                        "content": "Evidence",
                    }
                ]
            },
        ),
        (
            search.ExaKeyProvider,
            "api.exa.ai",
            "x-api-key",
            "fixture-key",
            "includeDomains",
            "numResults",
            {
                "results": [
                    {
                        "title": "Public Page",
                        "url": "https://www.example.com/post",
                        "highlights": ["Evidence"],
                    }
                ]
            },
        ),
    ],
)
async def test_provider_builds_correct_request_and_normalizes_result(
    monkeypatch,
    adapter,
    host,
    credential_header,
    credential,
    site_field,
    count_field,
    payload,
):
    async def response(request):
        assert request.url.host == host
        assert request.headers[credential_header] == credential
        body = json.loads(request.content)
        assert body["query"] == "public topic"
        assert body[site_field] in (["example.com"], "example.com")
        assert body[count_field] == 3
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(
        search,
        "http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(response)),
    )
    result = await adapter("fixture-key").search(
        "public topic", site="example.com", max_results=3
    )
    assert [(item.title, item.url, item.snippet) for item in result.results] == [
        ("Public Page", "https://www.example.com/post", "Evidence")
    ]


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (401, "auth_failed"),
        (403, "auth_failed"),
        (429, "rate_limited"),
        (502, "network_error"),
    ],
)
async def test_health_reports_only_sanitized_status(monkeypatch, status, reason):
    async def response(request):
        return httpx.Response(status, text="fixture-key from upstream")

    monkeypatch.setattr(
        search,
        "http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(response)),
    )
    result = await search.TavilyProvider("fixture-key").health_check()
    assert not result.ok and result.reason == reason
    assert "fixture-key" not in result.model_dump_json()


@pytest.mark.parametrize("wire", ["structured", "legacy_text", "rate_limited"])
async def test_exa_public_streamable_http_search_without_key(monkeypatch, wire):
    async def response(request):
        assert str(request.url) == "https://mcp.exa.ai/mcp"
        assert "authorization" not in request.headers
        payload = json.loads(request.content)
        if payload["method"] == "initialize":
            result = {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "mock", "version": "1"},
            }
        elif payload["method"] == "notifications/initialized":
            return httpx.Response(202)
        elif payload["method"] == "tools/list":
            result = {
                "tools": [{"name": "web_search_exa", "inputSchema": {"type": "object"}}]
            }
        else:
            assert payload["method"] == "tools/call"
            assert payload["params"] == {
                "name": "web_search_exa",
                "arguments": {"query": "public topic", "numResults": 5},
            }
            text = "Title: Public Page\nURL: https://example.com/post\nPublished: 2026-05-01\nAuthor: N/A\nHighlights:\nEvidence"
            result = {"content": [{"type": "text", "text": text}]}
            if wire == "rate_limited":
                result = {
                    "isError": True,
                    "_meta": {"ai.exa/rateLimited": True},
                    "content": [{"type": "text", "text": "upstream diagnostic"}],
                }
            if wire == "structured":
                result["structuredContent"] = {
                    "results": [
                        {
                            "title": "Public Page",
                            "url": "https://example.com/post",
                            "highlights": ["Evidence"],
                            "publishedDate": "2026-05-01",
                        }
                    ]
                }
        data = json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": result})
        if wire == "legacy_text" and payload["method"] == "tools/call":
            return httpx.Response(
                200,
                text="event: message\ndata: " + data + "\n\n",
                headers={"content-type": "text/event-stream"},
            )
        return httpx.Response(
            200, text=data, headers={"content-type": "application/json"}
        )

    monkeypatch.setattr(
        search,
        "http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(response)),
    )
    if wire == "rate_limited":
        with pytest.raises(search.ProviderFailure, match="^rate_limited$"):
            await search.ExaPublicProvider().search("public topic")
        return
    result = await search.ExaPublicProvider().search("public topic")
    assert result.results == [
        search.SearchResult(
            title="Public Page",
            url="https://example.com/post",
            snippet="Evidence",
            published_at="2026-05-01",
        )
    ]


async def test_exa_public_mcp_cleanup_preserves_timeout_reason(monkeypatch):
    from contextlib import asynccontextmanager

    from anyio import ClosedResourceError

    @asynccontextmanager
    async def interrupted_stream(*args, **kwargs):
        raise ExceptionGroup(
            "Search stream interrupted", [ClosedResourceError(), TimeoutError()]
        )
        yield

    monkeypatch.setattr(search, "streamable_http_client", interrupted_stream)
    result = await search.ExaPublicProvider().health_check()
    assert not result.ok and result.reason == "timeout"
