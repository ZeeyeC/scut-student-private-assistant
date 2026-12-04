"""Optional local FastEmbed model and SQLite vector rebuild worker."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

import anyio
import numpy as np
from sqlalchemy.exc import SQLAlchemyError

from app import knowledge_index, memories
from app.db_sessions import sqlite_transaction

MODEL = "BAAI/bge-small-zh-v1.5"
VECTOR_DIM = 512
MAX_QUERY_CHARS = 500
READY_MARKER = ".ready"
ERROR_MESSAGE = "本地语义模型不可用，请重新准备。关键词检索仍可使用。"
LOG = logging.getLogger(__name__)


def _normalize(vector):
    values = np.asarray(vector, dtype="<f4")
    if values.shape != (VECTOR_DIM,) or not np.isfinite(values).all():
        raise ValueError("Invalid embedding")
    norm = np.linalg.norm(values)
    if not np.isfinite(norm) or norm <= 0:
        raise ValueError("Invalid embedding norm")
    return values / norm


async def offload(function, *args):
    # Keep model ownership until its thread actually exits, even on cancellation.
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        with anyio.CancelScope(shield=True):
            await asyncio.gather(task, return_exceptions=True)
        raise


class SemanticIndex:
    def __init__(self, root: Path | str, *, embedder=None):
        self.root = Path(root)
        self.models_dir = self.root / "models"
        self.marker_path = self.models_dir / READY_MARKER
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._worker = None
        self._embedder_factory = (
            embedder
            if embedder is not None and not hasattr(embedder, "embed")
            else None
        )
        self._embedder = embedder if hasattr(embedder, "embed") else None
        self._status = "ready" if self._embedder is not None else "missing"

    @property
    def available(self):
        return self._status == "ready"

    async def status(self):
        result = {"available": self.available, "status": self._status, "model": MODEL}
        if self._status == "error":
            result["error"] = ERROR_MESSAGE
        return result

    def _create_embedder_sync(self, *, local_files_only):
        if self._embedder_factory is None:
            os.environ.setdefault("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")
            os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
            from fastembed import TextEmbedding

            factory = TextEmbedding
        else:
            factory = self._embedder_factory
        return factory(
            model_name=MODEL,
            cache_dir=str(self.models_dir),
            threads=2,
            local_files_only=local_files_only,
        )

    def _load_sync(self, local_files_only):
        embedder = self._embedder or self._create_embedder_sync(
            local_files_only=local_files_only
        )
        _normalize(next(iter(embedder.embed(["初始化"]))))
        return embedder

    def _embed_sync(self, inputs):
        blobs = [
            _normalize(vector).tobytes()
            for vector in self._embedder.embed(
                [i.content[: MAX_QUERY_CHARS * 4] for i in inputs]
            )
        ]
        if len(blobs) != len(inputs):
            raise ValueError("Unexpected embedding batch size")
        return blobs

    def _score_sync(self, query, vectors, limit):
        query_vec = _normalize(next(iter(self._embedder.query_embed(query))))
        matrix = np.frombuffer(
            b"".join(row[2] for row in vectors), dtype="<f4"
        ).reshape(-1, VECTOR_DIM)
        similarities = matrix @ query_vec
        order = sorted(
            range(len(vectors)), key=lambda i: (-similarities[i], vectors[i][0])
        )
        return {
            vectors[i][0]: {"revision": vectors[i][1], "score": float(similarities[i])}
            for i in order[:limit]
        }

    async def score(self, query, vectors, limit):
        if not (self.available and vectors and query.strip()) or self._lock.locked():
            return {}
        async with self._lock:
            try:
                return await offload(
                    self._score_sync, query.strip()[:MAX_QUERY_CHARS], vectors, limit
                )
            except Exception:
                self._status = "error"
                return {}

    async def embed_if_available(self, inputs):
        if not (self.available and inputs) or self._lock.locked():
            return []
        async with self._lock:
            try:
                return await offload(self._embed_sync, inputs)
            except Exception:
                self._status = "error"
                return []

    def remove_legacy_vectors(self):
        """Retire the old derived index after the business migration commits."""
        vectors = self.root / "vectors"
        if not vectors.exists() and not vectors.is_symlink():
            return
        if self.root.is_symlink() or vectors.is_symlink() or not vectors.is_dir():
            LOG.warning("旧语义缓存路径不是受管目录，已跳过清理")
            return
        try:
            shutil.rmtree(vectors)
        except OSError:
            LOG.warning("旧语义缓存清理失败，下次启动会重试")

    def schedule(self):
        self._wake.set()

    def start(self, sessions):
        self._worker = asyncio.create_task(self._rebuild(sessions))
        self.schedule()

    async def _rebuild(self, sessions):
        while True:
            await self._wake.wait()
            self._wake.clear()
            if self._status == "missing" and self.marker_path.is_file():
                async with self._lock:
                    if self._status == "missing":
                        self._status = "preparing"
                        try:
                            self._embedder = await offload(self._load_sync, True)
                            self._status = "ready"
                        except Exception:
                            self._status = "error"
            try:
                await self._drain(sessions)
            except SQLAlchemyError as exc:
                self._status = "error"
                LOG.error("SQLite 语义向量重建失败 (%s)", type(exc).__name__)

    async def _drain(self, sessions):
        while self.available:
            async with sqlite_transaction(sessions) as db:
                pending = await knowledge_index.pending_vectors(db)
                generations = db.info["data_generations"]
                snapshot = {
                    item.owner: generations.get(item.owner, 0) for item in pending
                }
            if not pending:
                return
            async with self._lock:
                if not self.available:
                    return
                try:
                    blobs = await offload(self._embed_sync, pending)
                except Exception:
                    self._status = "error"
                    return
            async with sqlite_transaction(sessions) as db:
                valid = {
                    owner
                    for owner, generation in snapshot.items()
                    if generations.get(owner, 0) == generation
                }
                memory_owners = {
                    item.owner for item in pending if item.kind == "memory"
                } & valid
                for owner in memory_owners:
                    await memories.reconcile(db, owner)
                if memory_owners:
                    await db.flush()
                # Re-read canonical eligibility only in this write transaction.
                keep = [
                    (item, blob)
                    for item, blob in zip(pending, blobs, strict=True)
                    if item.owner in valid
                ]
                await knowledge_index.save_vectors(
                    db, [item for item, _ in keep], [blob for _, blob in keep]
                )

    async def prepare(self):
        self._status = "preparing"
        async with self._lock:
            self._status = "preparing"
            try:
                if self._embedder_factory is None and self._embedder is None:
                    await self._prepare_process()
                    self._embedder = await offload(self._load_sync, True)
                else:
                    self.models_dir.mkdir(parents=True, exist_ok=True)
                    self._embedder = await offload(self._load_sync, False)
                    self.marker_path.write_text(MODEL, encoding="utf-8")
                self._status = "ready"
                self.schedule()
            except Exception:
                self._embedder = None
                self._status = "error"
            return await self.status()

    async def _prepare_process(self):
        env = {
            **os.environ,
            "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
        }
        for name in (
            "HF_TOKEN",
            "HUGGING_FACE_HUB_TOKEN",
            "MODEL_API_KEY",
            "OPENAI_API_KEY",
        ):
            env.pop(name, None)
        if getattr(sys, "frozen", False):
            command = [sys.executable, "--prepare-semantic", str(self.root)]
        else:
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
            command = [
                sys.executable,
                "-m",
                "app.semantic_index",
                "--prepare-semantic",
                str(self.root),
            ]
        process = await asyncio.create_subprocess_exec(
            *command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        try:
            async with asyncio.timeout(600):
                if await process.wait() != 0:
                    raise RuntimeError("Model download failed")
        finally:
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 5)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()

    async def close(self):
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
            self._worker = None


def prepare_worker(root):
    index = SemanticIndex(root)
    index.models_dir.mkdir(parents=True, exist_ok=True)
    index._load_sync(False)
    index.marker_path.write_text(MODEL, encoding="utf-8")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--prepare-semantic":
        raise SystemExit(2)
    raise SystemExit(prepare_worker(Path(sys.argv[2])))
