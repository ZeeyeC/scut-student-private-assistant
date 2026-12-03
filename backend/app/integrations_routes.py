"""Explicit per-owner connector configuration; no credential-bearing responses."""

import asyncio

from fastapi import APIRouter, Depends, Header, Request

from app import memories, search_settings, store
from app.contracts import StrictModel
from app.db_sessions import sqlite_transaction
from app.search_providers import SearchHealthStatus
from app.search_settings import SearchWrite, preferences


class SemanticWrite(StrictModel):
    enabled: bool


class Empty(StrictModel):
    pass


async def semantic_enabled(db, owner):
    r = await preferences(db, owner)
    return bool(r and r.data.get("semantic_enabled"))


def integrations_router(config, get_db, current_user):
    router = APIRouter(prefix="/api/integrations")

    @router.get("")
    async def status(request: Request, user=Depends(current_user), db=Depends(get_db)):
        owner = str(user.id)
        return {
            "semantic": {
                **await request.app.state.semantic_index.status(),
                "enabled": await semantic_enabled(db, owner),
            },
            "search": (await search_settings.read(db, config, owner)).status(),
        }

    @router.put("/semantic")
    async def semantic(
        body: SemanticWrite,
        request: Request,
        key: str = Header(alias="Idempotency-Key"),
        user=Depends(current_user),
        db=Depends(get_db),
    ):
        owner = str(user.id)

        async def op():
            await memories.idle(db, owner)
            r = await preferences(db, owner, True)
            r.data = {**r.data, "semantic_enabled": body.enabled}
            r.revision += 1
            await memories.epoch(db, owner)
            return {"enabled": body.enabled}

        return await store.mutate(
            db, owner, "semantic-settings", key, body.model_dump(), op
        )

    @router.post("/semantic/prepare")
    async def prepare(
        body: Empty,
        request: Request,
        key: str = Header(alias="Idempotency-Key"),
        user=Depends(current_user),
        db=Depends(get_db),
    ):
        index = request.app.state.semantic_index

        async def op():
            if (
                not getattr(request.app.state, "semantic_prepare_task", None)
                or request.app.state.semantic_prepare_task.done()
            ):
                task = asyncio.create_task(index.prepare())
                request.app.state.semantic_prepare_task = task
                request.app.state.running_tasks.add(task)
                task.add_done_callback(request.app.state.running_tasks.discard)
            return {"status": "preparing"}

        return await store.mutate(db, str(user.id), "semantic-prepare", key, {}, op)

    @router.post("/search/test", response_model=list[SearchHealthStatus])
    async def test_search(
        body: Empty, request: Request, user=Depends(current_user), db=Depends(get_db)
    ):
        settings = await search_settings.read(db, config, str(user.id))
        await db.commit()
        return await request.app.state.web_search.health(settings.keys)

    @router.put("/search")
    async def search(
        body: SearchWrite,
        request: Request,
        key: str = Header(alias="Idempotency-Key"),
        user=Depends(current_user),
        db=Depends(get_db),
    ):
        owner = str(user.id)

        async def op():
            saved = await search_settings.update(db, config, owner, body)
            request.app.state.web_search.invalidate(owner)
            return saved.status()

        result = await store.mutate(
            db, owner, "search-provider-settings", key, body.receipt_payload(), op
        )
        await db.commit()
        if body.changes():
            async with sqlite_transaction(request.app.state.sessions) as cleanup_db:
                await search_settings.prune_old_keys(cleanup_db, config, owner)
        return result

    return router
