import asyncio

import pytest

from app import search_providers as providers
from app import search_service as service


class Provider:
    def __init__(self, name, reason=None, gate=None):
        self.name = name
        self.reason = reason
        self.gate = gate
        self.calls = 0

    def is_configured(self):
        return True

    async def search(self, query, *, site=None, max_results=5):
        self.calls += 1
        if self.reason:
            raise providers.ProviderFailure(self.reason)
        return providers.SearchResponse(
            provider=self.name,
            query=query,
            results=[
                providers.SearchResult(
                    title="Public page",
                    url="https://example.com/article",
                    snippet="Test article",
                )
            ][:max_results],
        )

    async def health_check(self):
        self.gate[0].put_nowait(self.name)
        await self.gate[1].wait()
        return providers.SearchHealthStatus(
            provider=self.name, ok=True, latency_ms=10, reason="ok"
        )


@pytest.mark.parametrize("reason", ["rate_limited", "timeout", "auth_failed"])
async def test_failure_falls_back_and_cools_for_five_minutes(reason):
    time = [0]
    primary, default = Provider("bocha", reason), Provider("exa_public")
    search = service.SearchService(
        factory=lambda keys: [primary, default], clock=lambda: time[0]
    )
    assert (await search.search("alice", {}, "first")).provider == "exa_public"
    time[0] = 299
    assert (await search.search("alice", {}, "another query")).provider == "exa_public"
    assert primary.calls == 1
    time[0] = 300
    primary.reason = None
    assert (await search.search("alice", {}, "third query")).provider == "bocha"
    assert primary.calls == 2


async def test_cache_is_scoped_and_expires_after_fifteen_minutes():
    time = [0]
    public = Provider("exa_public")
    search = service.SearchService(factory=lambda keys: [public], clock=lambda: time[0])
    assert not (await search.search("alice", {}, "terms", site="Example.com")).cached
    time[0] = 899
    assert (await search.search("alice", {}, "terms", site="example.com")).cached
    assert not (await search.search("bob", {}, "terms", site="example.com")).cached
    assert not (
        await search.search("alice", {"exa": "other-key"}, "terms", site="example.com")
    ).cached
    time[0] = 900
    assert not (await search.search("alice", {}, "terms", site="example.com")).cached


async def test_health_checks_start_concurrently():
    pending = asyncio.Queue()
    release = asyncio.Event()
    a = Provider("bocha", gate=(pending, release))
    b = Provider("exa_public", gate=(pending, release))
    search = service.SearchService(factory=lambda keys: [a, b])
    task = asyncio.create_task(search.health({}))
    async with asyncio.timeout(1):
        assert {await pending.get(), await pending.get()} == {"bocha", "exa_public"}
        release.set()
        statuses = await task
    assert all(status.ok for status in statuses)


async def test_parallel_identical_searches_share_one_request_and_invalidation():
    entered = asyncio.Event()
    release = asyncio.Event()
    public = Provider("exa_public")
    original = public.search

    async def delayed(*args, **kwargs):
        entered.set()
        await release.wait()
        return await original(*args, **kwargs)

    public.search = delayed
    search = service.SearchService(factory=lambda keys: [public])
    first = asyncio.create_task(search.search("alice", {}, "terms"))
    second = asyncio.create_task(search.search("alice", {}, "terms"))
    await entered.wait()
    release.set()
    assert (await first).results == (await second).results
    assert public.calls == 1
    search.invalidate("alice")
    assert not (await search.search("alice", {}, "terms")).cached
    assert public.calls == 2
