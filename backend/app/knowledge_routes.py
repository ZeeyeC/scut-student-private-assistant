from typing import Literal

from fastapi import APIRouter, Depends, Form, Header, Query, Request, UploadFile

from app import (
    bibliography,
    knowledge,
    knowledge_folders,
    paper_metadata,
    search_settings,
    store,
)
from app.db import PaperEnrichment
from app.knowledge_contracts import (
    MAX_FILE_BYTES,
    BibliographyReceipt,
    DocumentReceipt,
    FolderAssignment,
    FolderCreate,
    FolderEdit,
    KnowledgeClassification,
    KnowledgeDelete,
    KnowledgeId,
    KnowledgeSearchRequest,
    KnowledgeWebCreate,
    PaperEnrichmentSettings,
    PaperEnrichmentStatus,
    PaperMetadata,
)


def knowledge_router(config, get_db, current_user):
    router = APIRouter(prefix="/api/knowledge")

    @router.get("/folders")
    async def folders(user=Depends(current_user), db=Depends(get_db)):
        return await knowledge_folders.list_folders(db, str(user.id))

    @router.get("/folders/{folder_id}")
    async def folder(folder_id: str, user=Depends(current_user), db=Depends(get_db)):
        owner = str(user.id)
        result = await knowledge_folders.owned(db, owner, folder_id)
        return knowledge_folders.view(result, await knowledge_folders.all_folders(db, owner))

    @router.post("/folders", status_code=201)
    async def create_folder(body: FolderCreate, key: str = Header(alias="Idempotency-Key"),
                            user=Depends(current_user), db=Depends(get_db)):
        return await knowledge_folders.create(db, str(user.id), body, key)

    @router.patch("/folders/{folder_id}")
    async def edit_folder(folder_id: str, body: FolderEdit, key: str = Header(alias="Idempotency-Key"),
                          user=Depends(current_user), db=Depends(get_db)):
        return await knowledge_folders.change(db, str(user.id), folder_id, body, key)

    @router.delete("/folders/{folder_id}")
    async def delete_folder(folder_id: str, body: KnowledgeDelete, key: str = Header(alias="Idempotency-Key"),
                            user=Depends(current_user), db=Depends(get_db)):
        return await knowledge_folders.remove(db, str(user.id), folder_id, body, key)

    @router.patch("/sources/{rid}/folder")
    async def assign_folder(rid: str, body: FolderAssignment, key: str = Header(alias="Idempotency-Key"),
                            user=Depends(current_user), db=Depends(get_db)):
        return await knowledge_folders.assign(db, str(user.id), rid, body, key)

    @router.get("/library")
    async def library(
        course_id: str | None = Query(None, max_length=100),
        folder_id: KnowledgeId | None = None,
        unclassified: bool = False,
        query: str = Query("", max_length=255),
        sort: Literal["newest", "name"] = "newest",
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=100),
        user=Depends(current_user), db=Depends(get_db),
    ):
        from app.knowledge_library import inventory
        return await inventory(db, str(user.id), config, course_id=course_id, folder_id=folder_id,
                               unclassified=unclassified, query=query, sort=sort,
                               offset=offset, limit=limit)

    @router.patch("/sources/{rid}/course")
    async def classify(
        rid: str, body: KnowledgeClassification,
        key: str = Header(alias="Idempotency-Key"),
        user=Depends(current_user), db=Depends(get_db),
    ):
        from app.knowledge_library import classify
        return await classify(db, str(user.id), rid, body, key)

    @router.get("/sources")
    async def sources(user=Depends(current_user), db=Depends(get_db)):
        return [
            knowledge_folders.source_view(r)
            for r in await store.rows(db, str(user.id), "knowledge_source")
        ]

    @router.get("/sources/{rid}")
    async def source(rid: str, request: Request, user=Depends(current_user), db=Depends(get_db)):
        resource = await store.owned(db, str(user.id), rid, "knowledge_source")
        if resource.data.get("doc_type") != "paper":
            return knowledge_folders.source_view(resource)
        enriched = await db.get(PaperEnrichment, resource.id)
        result = knowledge_folders.source_view(resource, enriched.data if enriched is not None else None)
        data = result["data"]
        metadata = PaperMetadata.model_validate(data["paper_metadata"])
        kind = data.get("citation_type", "misc")
        return {
            **result,
            "metadata_pending": resource.id in request.app.state.paper_lookup.pending,
            "citations": {
                "bibtex": bibliography.bibtex(metadata, kind),
                "gbt7714": bibliography.gbt7714(metadata, kind),
            },
        }

    @router.get("/paper-enrichment", response_model=PaperEnrichmentStatus)
    async def get_paper_enrichment(user=Depends(current_user), db=Depends(get_db)):
        return await paper_metadata.enrichment_settings(db, str(user.id))

    @router.put("/paper-enrichment", response_model=PaperEnrichmentStatus)
    async def put_paper_enrichment(
        body: PaperEnrichmentSettings, user=Depends(current_user), db=Depends(get_db)
    ):
        owner = str(user.id)
        resource = await search_settings.preferences(db, owner, create=True)
        if resource.data.get("paper_auto_enrich", False) != body.enabled:
            resource.data = {**resource.data, "paper_auto_enrich": body.enabled}
            resource.revision += 1
        return await paper_metadata.enrichment_settings(db, owner)

    @router.post("/documents", response_model=BibliographyReceipt | DocumentReceipt)
    async def upload(
        request: Request,
        file: UploadFile,
        course_id: str | None = Form(None),
        key: str = Header(alias="Idempotency-Key"),
        user=Depends(current_user),
        db=Depends(get_db),
    ):
        raw = await file.read(MAX_FILE_BYTES + 1)
        return await knowledge.create_document(
            db, str(user.id), request.app, file.filename, raw, course_id or None, key
        )

    @router.post("/web")
    async def web(
        body: KnowledgeWebCreate,
        key: str = Header(alias="Idempotency-Key"),
        user=Depends(current_user),
        db=Depends(get_db),
    ):
        return await knowledge.create_web(db, str(user.id), body, key)

    @router.post("/search")
    async def search(
        body: KnowledgeSearchRequest, user=Depends(current_user), db=Depends(get_db)
    ):
        return await knowledge.search_sources(
            db, str(user.id), body.query, body.source_ids, body.course_id, body.limit,
            unclassified=body.unclassified, folder_id=body.folder_id,
        )

    @router.delete("/sources/{rid}")
    async def delete(
        rid: str,
        body: KnowledgeDelete,
        key: str = Header(alias="Idempotency-Key"),
        user=Depends(current_user),
        db=Depends(get_db),
    ):
        return await store.mutate(
            db,
            str(user.id),
            "knowledge-delete:" + rid,
            key,
            body.model_dump(),
            lambda: knowledge.delete_source(
                db,
                str(user.id),
                config,
                rid,
                body.revision,
            ),
        )

    return router
