from typing import Literal

from fastapi import APIRouter, Depends, Form, Header, Query, UploadFile

from app import knowledge, knowledge_folders, store
from app.knowledge_contracts import (
    MAX_FILE_BYTES,
    FolderAssignment,
    FolderCreate,
    FolderEdit,
    KnowledgeClassification,
    KnowledgeDelete,
    KnowledgeId,
    KnowledgeSearchRequest,
    KnowledgeWebCreate,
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
    async def source(rid: str, user=Depends(current_user), db=Depends(get_db)):
        return knowledge_folders.source_view(await store.owned(db, str(user.id), rid, "knowledge_source"))

    @router.post("/documents")
    async def upload(
        file: UploadFile,
        course_id: str | None = Form(None),
        key: str = Header(alias="Idempotency-Key"),
        user=Depends(current_user),
        db=Depends(get_db),
    ):
        raw = await file.read(MAX_FILE_BYTES + 1)
        return await knowledge.create_document(
            db, str(user.id), config, file.filename, raw, course_id or None, key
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
