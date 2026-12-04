"""Recheck canonical facts after off-thread semantic scoring."""

from app import knowledge_index, memories, store
from app.db_sessions import sqlite_transaction
from app.integrations_routes import semantic_enabled


async def recall_preferences(app, owner, query=""):
    index = app.state.semantic_index
    async with sqlite_transaction(app.state.sessions) as db:
        baseline = await memories.recall(db, owner, query)
        baseline["retrieval_mode"] = "keyword"
        if not (
            query.strip()
            and baseline["enabled"]
            and index.available
            and await semantic_enabled(db, owner)
        ):
            return baseline
        generations = db.info.get("data_generations", {})
        generation = generations.get(owner, 0)
        records = [
            r.id
            for r in await store.rows(db, owner, "assistant_memory")
            if r.data["status"] == "active"
        ]
        vectors = await knowledge_index.memory_vectors(
            db, owner, baseline["epoch"], records
        )
        if not vectors:
            return baseline

    scores = await index.score(query, vectors, 200)
    async with sqlite_transaction(app.state.sessions) as db:
        if (
            not index.available
            or generations.get(owner, 0) != generation
            or not await semantic_enabled(db, owner)
        ):
            scores = {}
        result = await memories.recall(db, owner, query, semantic_scores=scores)
        if result["epoch"] != baseline["epoch"]:
            result = await memories.recall(db, owner, query)
            scores = {}
        result["retrieval_mode"] = "semantic+keyword" if scores else "keyword"
        return result
