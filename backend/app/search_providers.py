"""Provider-specific requests and normalized public search result contracts."""

import asyncio
import json
import re
from time import monotonic
from typing import Literal, Protocol
from urllib.parse import quote

import httpx
from anyio import BrokenResourceError, ClosedResourceError, EndOfStream
from fastapi import HTTPException
from mcp import ClientSession, McpError
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, Field

from app.web_research import parse_public_url

HealthReason = Literal[
    "ok", "unconfigured", "timeout", "rate_limited", "auth_failed", "network_error"
]
PROVIDER_KEYS = ("bocha", "tavily", "exa")
PROVIDER_TIMEOUT = 8


class SearchResult(BaseModel):
    title: str
    url: str
    snippet: str
    published_at: str | None = None
    score: float | None = None


class SearchResponse(BaseModel):
    provider: str
    query: str
    cached: bool = False
    results: list[SearchResult] = Field(default_factory=list)
    error: str | None = None


class SearchHealthStatus(BaseModel):
    provider: str
    ok: bool
    latency_ms: float | None = None
    reason: HealthReason


class SearchProvider(Protocol):
    name: str

    def is_configured(self) -> bool: ...

    async def search(
        self, query: str, *, site: str | None = None, max_results: int = 5
    ) -> SearchResponse: ...

    async def health_check(self) -> SearchHealthStatus: ...


class ProviderFailure(Exception):
    def __init__(self, reason: HealthReason):
        self.reason = reason
        super().__init__(reason)


def status_reason(code: int) -> HealthReason:
    if code == 429:
        return "rate_limited"
    if code in (408, 504):
        return "timeout"
    if code in (401, 403):
        return "auth_failed"
    return "network_error"


def failure_reason(exc: Exception) -> HealthReason:
    if isinstance(exc, ProviderFailure):
        return exc.reason
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "timeout"
    if isinstance(exc, httpx.HTTPStatusError):
        return status_reason(exc.response.status_code)
    if isinstance(exc, McpError):
        return status_reason(exc.error.code)
    if isinstance(exc, ExceptionGroup):
        for error in exc.exceptions:
            reason = failure_reason(error)
            if reason != "network_error":
                return reason
        return "network_error"
    if isinstance(
        exc,
        (
            httpx.RequestError,
            BrokenResourceError,
            ClosedResourceError,
            EndOfStream,
            KeyError,
            TypeError,
            ValueError,
        ),
    ):
        return "network_error"
    raise exc


def http_client():
    return httpx.AsyncClient(
        trust_env=False, timeout=PROVIDER_TIMEOUT, follow_redirects=False
    )


def _string(value):
    return value if isinstance(value, str) else ""


def _exa_snippet(row):
    highlights = row.get("highlights")
    if isinstance(highlights, list) and highlights:
        return "\n".join(_string(value) for value in highlights)
    return _string(row.get("text"))


class _Provider:
    name: str
    timeout = PROVIDER_TIMEOUT

    def __init__(self, key: str | None = None):
        self.key = key

    def is_configured(self) -> bool:
        return bool(self.key)

    async def search(
        self, query: str, *, site: str | None = None, max_results: int = 5
    ) -> SearchResponse:
        if not self.is_configured():
            raise ProviderFailure("unconfigured")
        try:
            async with asyncio.timeout(self.timeout):
                rows = await self._search(query, site, max_results)
            if not isinstance(rows, list):
                raise ValueError("Invalid search results")
        except (
            TimeoutError,
            httpx.HTTPError,
            McpError,
            ExceptionGroup,
            BrokenResourceError,
            ClosedResourceError,
            EndOfStream,
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            raise ProviderFailure(failure_reason(exc)) from None
        results = []
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            url = _string(row.get("url"))
            if self.key and (self.key in url or quote(self.key, safe="") in url):
                continue
            try:
                hostname = parse_public_url(url).hostname
            except HTTPException:
                continue
            if site:
                host = hostname.encode("idna").decode().lower().rstrip(".")
                if host != site and not host.endswith("." + site):
                    continue
            if url in seen:
                continue
            seen.add(url)
            score = row.get("score")
            results.append(
                SearchResult(
                    title=self._without_key(row.get("title"))[:300] or hostname,
                    url=url,
                    snippet=self._without_key(row.get("snippet"))[:1200],
                    published_at=self._without_key(row.get("published_at"))[:80]
                    or None,
                    score=score
                    if isinstance(score, (float, int)) and not isinstance(score, bool)
                    else None,
                )
            )
            if len(results) == max_results:
                break
        return SearchResponse(provider=self.name, query=query, results=results)

    def _without_key(self, value):
        text = _string(value)
        if self.key:
            return text.replace(self.key, "[已隐去]").replace(
                quote(self.key, safe=""), "[已隐去]"
            )
        return text

    async def health_check(self) -> SearchHealthStatus:
        if not self.is_configured():
            return SearchHealthStatus(
                provider=self.name, ok=False, reason="unconfigured"
            )
        start = monotonic()
        try:
            await self.search("campus library", max_results=1)
            reason = "ok"
        except ProviderFailure as exc:
            reason = exc.reason
        return SearchHealthStatus(
            provider=self.name,
            ok=reason == "ok",
            latency_ms=round((monotonic() - start) * 1000, 1),
            reason=reason,
        )

    async def _search(self, query, site, maximum):
        raise NotImplementedError


async def _post_json(url, headers, payload):
    async with http_client() as client:
        async with client.stream(
            "POST", url, headers=headers, json=payload
        ) as response:
            response.raise_for_status()
            raw = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                raw.extend(chunk)
                if len(raw) > 2 * 1024 * 1024:
                    raise ValueError("Search response too large")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("Invalid search response")
    return parsed


class BochaProvider(_Provider):
    name = "bocha"

    async def _search(self, query, site, maximum):
        payload = {"query": query, "count": maximum, "summary": True}
        if site:
            payload["include"] = site
        response = await _post_json(
            "https://api.bocha.cn/v1/web-search",
            {"Authorization": f"Bearer {self.key}"},
            payload,
        )
        code = response["code"]
        if code != 200:
            raise ProviderFailure(status_reason(code))
        data = response["data"]
        if not isinstance(data, dict):
            raise ValueError("Invalid Bocha response")
        web_pages = data.get("webPages") or {}
        if not isinstance(web_pages, dict):
            raise ValueError("Invalid Bocha pages")
        pages = web_pages.get("value", [])
        if not isinstance(pages, list):
            raise ValueError("Invalid Bocha result list")
        return [
            {
                "title": row.get("name"),
                "url": row.get("url"),
                "snippet": row.get("summary") or row.get("snippet"),
                "published_at": row.get("datePublished") or row.get("dateLastCrawled"),
            }
            for row in pages
            if isinstance(row, dict)
        ]


class TavilyProvider(_Provider):
    name = "tavily"

    async def _search(self, query, site, maximum):
        payload = {"query": query, "max_results": maximum}
        if site:
            payload["include_domains"] = [site]
        response = await _post_json(
            "https://api.tavily.com/search",
            {"Authorization": f"Bearer {self.key}"},
            payload,
        )
        rows = response["results"]
        if not isinstance(rows, list):
            raise ValueError("Invalid Tavily result list")
        return [
            {
                "title": row.get("title"),
                "url": row.get("url"),
                "snippet": row.get("content"),
                "published_at": row.get("published_date"),
                "score": row.get("score"),
            }
            for row in rows
            if isinstance(row, dict)
        ]


def _exa_results(rows):
    if not isinstance(rows, list):
        raise ValueError("Invalid Exa result list")
    return [
        {
            "title": row.get("title"),
            "url": row.get("url"),
            "snippet": _exa_snippet(row),
            "published_at": row.get("publishedDate"),
            "score": row.get("score"),
        }
        for row in rows
        if isinstance(row, dict)
    ]


class ExaKeyProvider(_Provider):
    name = "exa_key"

    async def _search(self, query, site, maximum):
        payload = {
            "query": query,
            "numResults": maximum,
            "contents": {"highlights": True},
        }
        if site:
            payload["includeDomains"] = [site]
        response = await _post_json(
            "https://api.exa.ai/search",
            {"x-api-key": self.key},
            payload,
        )
        return _exa_results(response["results"])


_EXA_TEXT_RESULT = re.compile(
    r"^Title:[ \t]*(?P<title>[^\n]*)\nURL:[ \t]*(?P<url>\S+)"
    r"(?:\nPublished:[ \t]*(?P<published_at>[^\n]*))?"
    r"(?:\nAuthor:[^\n]*)?"
    r"(?:\n(?:Highlights|Text):[ \t]*(?P<snippet>.*))?$",
    re.DOTALL,
)


class ExaPublicProvider(_Provider):
    name = "exa_public"
    timeout = 16

    def is_configured(self) -> bool:
        return True

    async def _search(self, query, site, maximum):
        arguments = {
            "query": f"site:{site} {query}" if site else query,
            "numResults": maximum,
        }
        async with http_client() as client:
            async with streamable_http_client(
                "https://mcp.exa.ai/mcp", http_client=client
            ) as (reader, writer, _):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    result = await session.call_tool("web_search_exa", arguments)
        if result.isError:
            limited = result.meta and result.meta.get("ai.exa/rateLimited") is True
            raise ProviderFailure("rate_limited" if limited else "network_error")
        if result.structuredContent is not None:
            return _exa_results(result.structuredContent["results"])
        rows = []
        recognized = False
        for item in result.content:
            if item.type != "text":
                continue
            if (
                item.text.strip()
                == "No search results found. Please try a different query."
            ):
                recognized = True
            for block in item.text.replace("\r\n", "\n").split("\n\n---\n\n"):
                match = _EXA_TEXT_RESULT.match(block.strip())
                if match:
                    recognized = True
                    row = match.groupdict()
                    if row["published_at"] == "N/A":
                        row["published_at"] = None
                    row["snippet"] = _string(row["snippet"]).strip()
                    rows.append(row)
        if not recognized:
            raise ProviderFailure("network_error")
        return rows


def build_providers(keys: dict[str, str]) -> list[SearchProvider]:
    return [
        BochaProvider(keys.get("bocha")),
        TavilyProvider(keys.get("tavily")),
        ExaKeyProvider(keys.get("exa")),
        ExaPublicProvider(),
    ]
