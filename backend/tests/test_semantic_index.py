import asyncio
import threading

import numpy as np
import pytest

from app.knowledge_index import VectorInput
from app.semantic_index import VECTOR_DIM, SemanticIndex

CLUSTERS = [
    ("微积分", "高数", "导数", "极限", "积分"),
    ("力学", "电磁", "物理", "牛顿"),
    ("编程", "算法", "代码", "数据结构"),
]


class FakeChineseEmbedder:
    def __init__(self, *, local_files_only=False, **_):
        self.local_files_only = local_files_only

    def _vec(self, text):
        vector = [0.0] * VECTOR_DIM
        for idx, words in enumerate(CLUSTERS):
            vector[idx] = float(sum(text.count(word) for word in words) * 10)
        for ch in text:
            vector[16 + (ord(ch) % (VECTOR_DIM - 16))] += 1.0
        vector[0] = vector[0] or 0.01
        return vector

    def embed(self, texts):
        return [self._vec(text) for text in texts]

    def query_embed(self, query):
        return [self._vec(query)]


@pytest.mark.asyncio
async def test_status_missing_no_autodownload(tmp_path):
    index = SemanticIndex(tmp_path)
    assert await index.status() == {
        "available": False,
        "status": "missing",
        "model": "BAAI/bge-small-zh-v1.5",
    }
    assert await index.score("微积分", [("chunk", 1, b"")], 1) == {}
    assert not index.models_dir.exists()


@pytest.mark.asyncio
async def test_normalized_float32_vectors_and_ranking(tmp_path):
    index = SemanticIndex(tmp_path, embedder=FakeChineseEmbedder())
    records = [
        VectorInput("document", "math", "alice", 1, 3, "极限与导数积分"),
        VectorInput("document", "phys", "alice", 2, 3, "牛顿力学与电磁"),
    ]
    blobs = await index.embed_if_available(records)
    assert all(len(blob) == VECTOR_DIM * 4 for blob in blobs)
    assert all(
        np.linalg.norm(np.frombuffer(blob, dtype="<f4")) == pytest.approx(1)
        for blob in blobs
    )
    scores = await index.score(
        "微积分导数复习",
        [
            (record.ident, record.revision, blob)
            for record, blob in zip(records, blobs, strict=True)
        ],
        2,
    )
    assert list(scores) == ["math", "phys"]
    assert scores["math"]["score"] > scores["phys"]["score"]
    assert scores["phys"]["revision"] == 2


@pytest.mark.asyncio
async def test_cancel_retains_model_lock_without_blocking_keyword_fallback(tmp_path):
    started, release = threading.Event(), threading.Event()
    embedder = FakeChineseEmbedder()

    def slow_embed(texts):
        started.set()
        assert release.wait(5)
        return [[0.1] * VECTOR_DIM for _ in texts]

    embedder.embed = slow_embed
    index = SemanticIndex(tmp_path, embedder=embedder)
    task = asyncio.create_task(
        index.embed_if_available([VectorInput("document", "r1", "alice", 2, 1, "正文")])
    )
    try:
        assert await asyncio.to_thread(started.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        assert index._lock.locked()
        assert (
            await asyncio.wait_for(index.score("微积分", [("chunk", 1, b"")], 0.2), 0.2)
            == {}
        )
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not index._lock.locked()


def test_legacy_cleanup_preserves_model_cache_and_refuses_link(tmp_path):
    index = SemanticIndex(tmp_path / "knowledge-index")
    index.models_dir.mkdir(parents=True)
    index.marker_path.write_text("ready")
    vectors = index.root / "vectors"
    vectors.mkdir()
    (vectors / "legacy.sqlite").write_text("old derived index")
    index.remove_legacy_vectors()
    assert not vectors.exists() and index.marker_path.read_text() == "ready"

    other = tmp_path / "outside"
    other.mkdir()
    sentinel = other / "important"
    sentinel.write_text("keep")
    vectors.symlink_to(other, target_is_directory=True)
    index.remove_legacy_vectors()
    assert vectors.is_symlink() and sentinel.read_text() == "keep"
