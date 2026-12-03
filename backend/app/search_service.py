"""Owner-scoped search orchestration independent of the Agent and HTTP routes."""

import asyncio
import re
from collections import OrderedDict
from time import monotonic

from app.search_providers import ProviderFailure, SearchResponse, build_providers
from app.store import digest

CACHE_SECONDS = 15 * 60
COOLDOWN_SECONDS = 5 * 60
CACHE_LIMIT = 256
SITE_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class SearchInputError(ValueError):
    pass


def normalize(query, site, max_results):
    query = query.strip()
    if not query or len(query) > 300:
        raise SearchInputError("搜索词应为1至300字")
    if type(max_results) is not int or not 1 <= max_results <= 20:
        raise SearchInputError("结果条数应为1至20")
    if site is not None:
        try:
            site = site.strip().rstrip(".").encode("idna").decode("ascii").lower()
        except UnicodeError:
            raise SearchInputError("网站限定应为域名") from None
        if (
            len(site) > 253
            or "." not in site
            or any(not SITE_LABEL.fullmatch(label) for label in site.split("."))
        ):
            raise SearchInputError("网站限定应为域名")
    return query, site


class SearchService:
    def __init__(self, *, factory=build_providers, clock=monotonic):
        self.factory = factory
        self.clock = clock
        self.cache = OrderedDict()
        self.cooldowns = {}
        self.inflight = {}
        self.tasks = set()

    async def search(self, owner, keys, query, *, site=None, max_results=5):
        query, site = normalize(query, site, max_results)
        if any(
            secret in query or (site is not None and secret in site)
            for secret in keys.values()
        ):
            raise SearchInputError("搜索条件中不能包含检索凭据")
        cache_key = (owner, digest(keys), query, site, max_results)
        now = self.clock()
        if cached := self.cache.get(cache_key):
            expires, response = cached
            if now < expires:
                self.cache.move_to_end(cache_key)
                return response.model_copy(update={"cached": True}, deep=True)
            del self.cache[cache_key]
        if cache_key not in self.inflight:
            task = asyncio.create_task(self._search(cache_key, keys))
            self.inflight[cache_key] = task
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        response = await asyncio.shield(self.inflight[cache_key])
        return response.model_copy(deep=True)

    async def _search(self, cache_key, keys):
        owner, config_id, query, site, maximum = cache_key
        task = asyncio.current_task()
        try:
            now = self.clock()
            self.cooldowns = {
                key: end for key, end in self.cooldowns.items() if end > now
            }
            for provider in self.factory(keys):
                circuit = (owner, config_id, provider.name)
                if not provider.is_configured() or circuit in self.cooldowns:
                    continue
                try:
                    response = await provider.search(
                        query, site=site, max_results=maximum
                    )
                except ProviderFailure as exc:
                    if (
                        exc.reason in {"rate_limited", "timeout", "auth_failed"}
                        and self.inflight.get(cache_key) is task
                    ):
                        self.cooldowns[circuit] = self.clock() + COOLDOWN_SECONDS
                    continue
                if self.inflight.get(cache_key) is task:
                    self.cache[cache_key] = (self.clock() + CACHE_SECONDS, response)
                    if len(self.cache) > CACHE_LIMIT:
                        self.cache.popitem(last=False)
                return response
            return SearchResponse(
                provider="", query=query, error="搜索渠道暂不可用，请稍后再试"
            )
        finally:
            if self.inflight.get(cache_key) is task:
                del self.inflight[cache_key]

    async def health(self, keys):
        statuses = await asyncio.gather(
            *(provider.health_check() for provider in self.factory(keys))
        )
        return sorted(
            statuses,
            key=lambda status: (
                not status.ok,
                status.latency_ms if status.latency_ms is not None else float("inf"),
            ),
        )

    def invalidate(self, owner):
        self.cache = OrderedDict(
            (key, value) for key, value in self.cache.items() if key[0] != owner
        )
        self.cooldowns = {
            key: end for key, end in self.cooldowns.items() if key[0] != owner
        }
        self.inflight = {
            key: task for key, task in self.inflight.items() if key[0] != owner
        }

    async def close(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
