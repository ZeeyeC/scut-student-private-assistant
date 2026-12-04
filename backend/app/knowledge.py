"""Canonical owned study sources. Derived indexes are never an authority."""

import asyncio
import hashlib
import re
import zipfile
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import text as sql_text

from app import bibliography, knowledge_index, memories, paper_metadata, store
from app.db import Resource, now
from app.knowledge_contracts import (
    CHUNK_OVERLAP,
    CHUNK_SIZE,
    MAX_DOCUMENT_CHARS,
    MAX_FILE_BYTES,
    MAX_PDF_PAGES,
    MAX_SOURCES_PER_OWNER,
    MAX_ZIP_MEMBERS,
    MAX_ZIP_SINGLE_MEMBER_BYTES,
    MAX_ZIP_UNCOMPRESSED_BYTES,
    SUPPORTED_EXTENSIONS,
    PaperMetadata,
)


def safe_filename(name):
    name = (name or "").replace("\\", "/").split("/")[-1].strip()
    if not name or len(name) > 255 or any(ord(c) < 32 for c in name):
        raise HTTPException(422, "资料文件名无效")
    return name


def validate_document(name, raw):
    fmt = SUPPORTED_EXTENSIONS.get(Path(name).suffix.lower())
    if not fmt:
        raise HTTPException(422, "仅支持 PDF、DOCX、PPTX、XLSX、TXT、MD、BIB、RIS 资料")
    if len(raw) > MAX_FILE_BYTES:
        raise HTTPException(413, "资料不能超过20 MiB")
    if not raw:
        raise HTTPException(422, "资料为空")
    if fmt == "pdf" and not raw.startswith(b"%PDF-"):
        raise HTTPException(422, "PDF内容与格式不符")
    if fmt in {"docx", "pptx", "xlsx"}:
        try:
            with zipfile.ZipFile(BytesIO(raw)) as archive:
                members = archive.infolist()
                if (
                    len(members) > MAX_ZIP_MEMBERS
                    or sum(i.file_size for i in members) > MAX_ZIP_UNCOMPRESSED_BYTES
                ):
                    raise ValueError()
                for m in members:
                    if (
                        m.file_size > MAX_ZIP_SINGLE_MEMBER_BYTES
                        or m.flag_bits & 1
                        or m.filename.startswith(("/", "\\"))
                        or ".." in Path(m.filename).parts
                    ):
                        raise ValueError()
                    if m.file_size > max(1024 * 1024, m.compress_size * 500):
                        raise ValueError()
                expected = {
                    "docx": "word/document.xml",
                    "pptx": "ppt/presentation.xml",
                    "xlsx": "xl/workbook.xml",
                }[fmt]
                if (
                    expected not in archive.namelist()
                    or "[Content_Types].xml" not in archive.namelist()
                ):
                    raise ValueError()
                # Verify CRC/deflate before handing content to a third-party parser.
                if archive.testzip():
                    raise ValueError()
        except (ValueError, OSError, zipfile.BadZipFile, RuntimeError):
            raise HTTPException(422, "Office资料无效、加密或解压后过大") from None
    if fmt in {"txt", "md", "bib", "ris"}:
        try:
            text = raw.decode("utf-8-sig")
            if "\x00" in text:
                raise ValueError()
        except (UnicodeDecodeError, ValueError):
            raise HTTPException(422, "文本资料请保存为UTF-8编码") from None
    return fmt


def chunks_for(parts):
    chunks = []
    total = 0
    truncated = False
    for location, text in parts:
        text = text.strip()
        if not text:
            continue
        remaining = MAX_DOCUMENT_CHARS - total
        if remaining <= 0:
            truncated = True
            break
        if len(text) > remaining:
            text = text[:remaining]
            truncated = True
        total += len(text)
        for start in range(0, len(text), CHUNK_SIZE - CHUNK_OVERLAP):
            excerpt = text[start : start + CHUNK_SIZE].strip()
            if excerpt:
                chunks.append(
                    {"id": str(len(chunks) + 1), "text": excerpt, "location": location}
                )
    if not chunks:
        raise HTTPException(
            422, "没有可读取的文字；扫描件请转为文本PDF，作业截图可使用图片识别"
        )
    return chunks, truncated


def extract_document(path, fmt):
    if fmt == "pdf":
        from pypdf import PdfReader

        reader = PdfReader(path)
        if reader.is_encrypted:
            raise HTTPException(422, "请先解除PDF密码保护")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise HTTPException(413, "PDF页数过多，请拆分资料")
        parts = []
        total = 0
        for i, page in enumerate(reader.pages):
            content = page.extract_text() or ""
            parts.append((f"第{i + 1}页", content))
            total += len(content)
            if i >= 1 and total >= MAX_DOCUMENT_CHARS:
                break
        identifiers = "\n".join(content[:MAX_DOCUMENT_CHARS] for _, content in parts[:2])
        doi, arxiv_id = paper_metadata.extract_ids(identifiers)
        return (*chunks_for(parts), doi, arxiv_id)
    if fmt in {"txt", "md"}:
        text = Path(path).read_text(encoding="utf-8-sig")
    else:
        from markitdown import MarkItDown

        text = MarkItDown(enable_plugins=False).convert(str(path)).text_content
    # Converted Office positions are paragraph positions, never fabricated page numbers.
    return (*chunks_for(
        [(f"段落{i + 1}", p) for i, p in enumerate(re.split(r"\n\s*\n", text))]
    ), None, None)


def storage_path(config, owner, name):
    # Only generated paths can reach disk, even when loading old or restored resources.
    UUID(owner)
    relative = Path(name)
    if (
        len(relative.parts) != 3
        or relative.parts[:2] != ("knowledge", owner)
        or not re.fullmatch(
            r"[a-f0-9-]{36}\.(pdf|docx|pptx|xlsx|txt|md)", relative.name
        )
    ):
        raise HTTPException(422, "资料存储标识无效")
    base = Path(config.upload_dir).resolve()
    path = base / relative
    if (
        path.is_symlink()
        or any(parent.is_symlink() for parent in (path.parent, path.parent.parent))
        or not path.resolve().is_relative_to(base)
    ):
        raise HTTPException(422, "资料存储路径无效")
    return path


async def check_course(db, owner, course_id):
    if course_id:
        await store.owned(db, owner, course_id, "course")


async def ensure_capacity(db, owner, new_count=1):
    if len(await store.rows(db, owner, "knowledge_source")) + new_count > MAX_SOURCES_PER_OWNER:
        raise HTTPException(422, "最多保存100份资料，请先整理")


async def create_document(db, owner, app, name, raw, course_id, key):
    name = safe_filename(name)
    fmt = validate_document(name, raw)
    config = app.state.config
    fingerprint = {
        "filename": name,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "course_id": course_id,
    }
    replay = await store.replay(db, owner, "knowledge-document", key, fingerprint)
    if replay:
        return replay.result
    await check_course(db, owner, course_id)
    await ensure_capacity(db, owner)
    generation = db.info.get("data_generations", {}).get(owner, 0)
    if fmt in {"bib", "ris"}:
        return await import_references(
            db, owner, raw, fmt, course_id, key, fingerprint, generation,
        )
    semantic = await embedding_context(db, owner)
    # Release the authentication transaction before parsing; repeat all write checks after.
    await db.commit()
    ident = str(uuid4())
    storage = f"knowledge/{owner}/{ident}.{fmt}"
    path = storage_path(config, owner, storage)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    try:
        async with asyncio.timeout(45):
            chunks, truncated, doi, arxiv_id = await asyncio.to_thread(
                extract_document, str(path), fmt
            )
        paper = (
            PaperMetadata(title=Path(name).stem or name, doi=doi, arxiv_id=arxiv_id)
            if doi or arxiv_id else None
        )
        inputs, blobs = await embed_source(semantic, owner, ident, chunks)

        await db.execute(sql_text("BEGIN IMMEDIATE"))
        if db.info.get("data_generations", {}).get(owner, 0) != generation:
            raise HTTPException(409, "资料已清空，本次上传已取消，请重新选择")
        replay = await store.replay(db, owner, "knowledge-document", key, fingerprint)
        if replay:
            path.unlink(missing_ok=True)
            return replay.result
        await check_course(db, owner, course_id)
        await ensure_capacity(db, owner)
        job = None
        if paper:
            consent = await paper_metadata.consent_revision(db, owner)
            if consent is not None:
                job = paper_metadata.EnrichmentJob(
                    owner, ident, storage, paper, generation,
                    await paper_metadata.current_epoch(db, owner), consent,
                )

        async def op():
            r = Resource(
                id=ident,
                owner_id=owner,
                kind="knowledge_source",
                data={
                    "filename": name,
                    "title": name,
                    "format": fmt,
                    "course_id": course_id,
                    "chunks": chunks,
                    "storage_name": storage,
                    "size_bytes": len(raw),
                    "created_at": now().isoformat(),
                    "truncated": truncated,
                    "untrusted": True,
                    **(
                        {"doc_type": "paper", "paper_metadata": paper.model_dump(mode="json")}
                        if paper else {}
                    ),
                },
            )
            db.add(r)
            await db.flush()
            if blobs:
                await knowledge_index.save_vectors(db, inputs, blobs)
            knowledge_index.schedule(db)
            return {"id": r.id, "revision": r.revision}

        result = await store.mutate(
            db, owner, "knowledge-document", key, fingerprint, op
        )
        await db.commit()
    except BaseException as exc:
        path.unlink(missing_ok=True)
        if isinstance(exc, (HTTPException, asyncio.CancelledError)):
            raise
        raise HTTPException(
            422, "资料解析失败、超时或文件损坏，请导出副本后重试"
        ) from None
    if job:
        paper_metadata.schedule_enrichment(app, job)
    return result


async def import_references(db, owner, raw, fmt, course_id, key, fingerprint, generation):
    await db.commit()
    try:
        async with asyncio.timeout(45):
            references = await asyncio.to_thread(
                bibliography.parse_bibliography, raw.decode("utf-8-sig"), fmt,
            )
    except (ValueError, TimeoutError) as exc:
        detail = str(exc) if isinstance(exc, ValueError) else "书目解析超时"
        raise HTTPException(422, detail) from None
    await db.execute(sql_text("BEGIN IMMEDIATE"))
    if db.info["data_generations"].get(owner, 0) != generation:
        raise HTTPException(409, "资料已清空，本次上传已取消，请重新选择")

    async def op():
        await check_course(db, owner, course_id)
        await ensure_capacity(db, owner, len(references))
        sources = []
        created_at = now().isoformat()
        for reference in references:
            paper = reference.metadata
            citation = bibliography.gbt7714(paper, reference.kind)
            content = "\n".join(filter(None, (citation, paper.abstract)))
            chunks, truncated = chunks_for([("书目记录", content)])
            sources.append(Resource(owner_id=owner, kind="knowledge_source", data={
                "filename": paper.title[:255],
                "title": paper.title,
                "format": fmt,
                "course_id": course_id,
                "doc_type": "paper",
                "paper_metadata": paper.model_dump(mode="json"),
                "citation_type": reference.kind,
                "chunks": chunks,
                "created_at": created_at,
                "truncated": truncated,
                "untrusted": True,
            }))
        db.add_all(sources)
        await db.flush()
        knowledge_index.schedule(db)
        imported = [{"id": source.id, "revision": source.revision} for source in sources]
        return {**imported[0], "imported": imported}

    return await store.mutate(db, owner, "knowledge-document", key, fingerprint, op)


async def create_web(db, owner, body, key):
    payload = body.model_dump(mode="json")
    replay = await store.replay(db, owner, "knowledge-web", key, payload)
    if replay:
        return replay.result
    await check_course(db, owner, body.course_id)
    await ensure_capacity(db, owner)
    generation = db.info.get("data_generations", {}).get(owner, 0)
    semantic = await embedding_context(db, owner)
    await db.commit()
    from app.web_research import read_webpage

    page = await read_webpage(body.url)
    ident = str(uuid4())
    chunks, truncated = chunks_for(
        [(f"网页段落{i + 1}", p) for i, p in enumerate(page["text"].split("\n\n"))]
    )
    inputs, blobs = await embed_source(semantic, owner, ident, chunks)
    await db.execute(sql_text("BEGIN IMMEDIATE"))
    if db.info.get("data_generations", {}).get(owner, 0) != generation:
        raise HTTPException(409, "资料已清空，本次网页保存已取消")
    await check_course(db, owner, body.course_id)
    await ensure_capacity(db, owner)

    async def op():
        title = (body.title or page["title"])[:255]
        r = Resource(
            id=ident,
            owner_id=owner,
            kind="knowledge_source",
            data={
                "filename": title,
                "title": title,
                "format": "web",
                "course_id": body.course_id,
                "chunks": chunks,
                "url": page["url"],
                "created_at": now().isoformat(),
                "truncated": truncated,
                "untrusted": True,
            },
        )
        db.add(r)
        await db.flush()
        if blobs:
            await knowledge_index.save_vectors(db, inputs, blobs)
        knowledge_index.schedule(db)
        return {"id": r.id, "revision": r.revision}

    return await store.mutate(db, owner, "knowledge-web", key, payload, op)


async def embedding_context(db, owner):
    from app.integrations_routes import semantic_enabled

    index = db.info.get("semantic_index")
    if index is not None and index.available and await semantic_enabled(db, owner):
        flags = await memories.settings(db, owner)
        return index, flags.data["privacy_epoch"] if flags else 0
    return None


async def embed_source(context, owner, ident, chunks):
    if context is None:
        return [], []
    index, epoch = context
    inputs = [
        knowledge_index.VectorInput("document", ident + ":" + c["id"], owner, 1, epoch, c["text"])
        for c in chunks
    ]
    return inputs, await index.embed_if_available(inputs)


async def search_sources(
    db, owner, query, source_ids=None, course_id=None, limit=8, *,
    unclassified=False, folder_id=None, scoped=False,
):
    from app import knowledge_folders
    from app.knowledge_contracts import RAGHit

    if not query.strip() or len(query) > 500:
        raise HTTPException(422, "检索词应为1至500字")
    await check_course(db, owner, course_id)
    if folder_id:
        await knowledge_folders.owned(db, owner, folder_id)
    if source_ids is not None:
        for sid in source_ids:
            await store.owned(db, owner, sid, "knowledge_source")

    limit = min(20 if scoped else 8, limit)
    scope = knowledge_index.scope_parameters(owner, source_ids, course_id, unclassified, folder_id)
    keyword = await knowledge_index.keyword_hits(db, query, scope, 2 * limit)
    context = await embedding_context(db, owner)
    scores = {}
    semantic = {}
    if context:
        index, epoch = context
        vectors = await knowledge_index.document_vectors(db, scope, epoch)
        if vectors:
            generations = db.info.get("data_generations", {})
            generation = generations.get(owner, 0)
            await db.commit()
            scores = await index.score(query, vectors, 2 * limit)
            await db.execute(sql_text("BEGIN IMMEDIATE"))
            db.expire_all()
            keyword = await knowledge_index.keyword_hits(db, query, scope, 2 * limit)
            if await embedding_context(db, owner) != context or generations.get(owner, 0) != generation:
                scores = {}
            else:
                current_hits = await knowledge_index.vector_hits(db, scope, list(scores))
                semantic = {
                    h["id"]: h for h in current_hits
                    if h["revision"] == scores[h["id"]]["revision"]
                }
                scores = {key: score for key, score in scores.items() if key in semantic}

    ranked = {
        h["id"]: (h, 1 / (60 + rank), "fts5") for rank, h in enumerate(keyword, 1)
    }
    for rank, (ident, score) in enumerate(scores.items(), 1):
        if score["score"] >= 0.5 or ident in ranked:
            keyword_score = ranked[ident][1] if ident in ranked else 0
            ranked[ident] = (
                semantic[ident], keyword_score + 1 / (60 + rank),
                "hybrid" if keyword_score else "vector",
            )

    items = []
    folders = await knowledge_folders.all_folders(db, owner) if scoped and ranked else {}
    for hit, score, source_type in sorted(ranked.values(), key=lambda row: (-row[1], row[0]["id"]))[:limit]:
        if scoped:
            folder = folders.get(hit["folder_id"])
            items.append(RAGHit(
                document_id=hit["source_id"], chunk_id=hit["chunk_id"],
                document_title=hit["title"] or hit["filename"] or "资料",
                folder_path=knowledge_folders.view(folder, folders)["path"] if folder else None,
                content=hit["text"], score=score, source_type=source_type,
                location=hit["location"], url=hit["url"],
            ).model_dump())
        else:
            items.append({
                name: hit[name]
                for name in ("source_id", "chunk_id", "title", "filename", "location", "text", "url")
            } | {"score": score, "untrusted": True})
    return {"items": items, "mode": "semantic+keyword" if scores else "keyword"}


async def delete_source(db, owner, config, rid, revision):
    r = await store.owned(db, owner, rid, "knowledge_source")
    store.revision(r, revision)
    await memories.idle(db, owner)
    if r.data.get("storage_name"):
        storage_path(config, owner, r.data["storage_name"]).unlink(missing_ok=True)
    await memories.epoch(db, owner)
    await db.delete(r)
    await db.flush()
    return {"deleted": True, "id": rid}
