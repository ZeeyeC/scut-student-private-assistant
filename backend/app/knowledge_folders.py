"""Owner-scoped virtual folders. File contents and paths stay with the source."""

from fastapi import HTTPException
from sqlalchemy import select, text, update

from app import store
from app.db import Folder, Resource, now

MAX_FOLDERS = 200
SUBTREE = """
    WITH RECURSIVE subtree(id) AS (
        SELECT id FROM folders WHERE id = :folder AND owner_id = :owner
        UNION
        SELECT f.id FROM folders AS f JOIN subtree AS s ON f.parent_id = s.id
        WHERE f.owner_id = :owner
    )
    SELECT id FROM subtree
"""


def view(folder, by_id):
    names = [folder.name]
    parent = folder.parent_id
    while parent in by_id:
        ancestor = by_id[parent]
        names.append(ancestor.name)
        parent = ancestor.parent_id
    return {
        "id": folder.id,
        "name": folder.name,
        "parent_id": folder.parent_id,
        "scope_type": folder.scope_type,
        "revision": folder.revision,
        "path": " / ".join(reversed(names)),
    }


async def all_folders(db, owner):
    rows = await db.scalars(
        select(Folder).where(Folder.owner_id == owner).order_by(Folder.name, Folder.id)
    )
    return {row.id: row for row in rows}


async def list_folders(db, owner):
    folders = await all_folders(db, owner)
    return sorted(
        (view(folder, folders) for folder in folders.values()),
        key=lambda folder: (folder["path"].casefold(), folder["id"]),
    )


async def owned(db, owner, folder_id):
    folder = await db.get(Folder, folder_id)
    if folder is None or folder.owner_id != owner:
        raise HTTPException(404, "文件夹不存在")
    return folder


async def subtree(db, owner, folder_id):
    return set(await db.scalars(text(SUBTREE), {"owner": owner, "folder": folder_id}))


async def effective_scope(db, owner, selected, requested=None):
    if selected:
        members = await subtree(db, owner, selected)
        if not members:
            raise HTTPException(404, "本轮选用的文件夹已移除")
        if requested and requested not in members:
            raise HTTPException(404, "文件夹不在本轮选择范围内")
    elif requested:
        await owned(db, owner, requested)
    return requested or selected


async def create(db, owner, body, key):
    async def operation():
        folders = await all_folders(db, owner)
        if len(folders) >= MAX_FOLDERS:
            raise HTTPException(422, "最多创建 200 个文件夹")
        if body.parent_id:
            await owned(db, owner, body.parent_id)
        folder = Folder(owner_id=owner, **body.model_dump())
        db.add(folder)
        await db.flush()
        return view(folder, folders)

    return await store.mutate(
        db, owner, "knowledge-folder-create", key, body.model_dump(), operation
    )


async def change(db, owner, folder_id, body, key):
    from app import memories

    async def operation():
        folder = await owned(db, owner, folder_id)
        store.revision(folder, body.revision)
        await memories.idle(db, owner)
        if body.parent_id:
            await owned(db, owner, body.parent_id)
            if body.parent_id in await subtree(db, owner, folder_id):
                raise HTTPException(422, "不能把文件夹移入自身或其子文件夹")
        if (folder.name, folder.parent_id, folder.scope_type) != (
            body.name,
            body.parent_id,
            body.scope_type,
        ):
            folder.name, folder.parent_id, folder.scope_type = (
                body.name,
                body.parent_id,
                body.scope_type,
            )
            folder.revision += 1
            await db.flush()
        return view(folder, await all_folders(db, owner))

    return await store.mutate(
        db,
        owner,
        f"knowledge-folder-edit:{folder_id}",
        key,
        body.model_dump(),
        operation,
    )


async def remove(db, owner, folder_id, body, key):
    from app import memories
    from app.knowledge_index import schedule

    async def operation():
        folder = await owned(db, owner, folder_id)
        store.revision(folder, body.revision)
        await memories.idle(db, owner)
        members = await subtree(db, owner, folder_id)
        await db.execute(
            update(Resource)
            .where(
                Resource.owner_id == owner,
                Resource.kind == "knowledge_source",
                Resource.folder_id.in_(members),
            )
            .values(folder_id=None, revision=Resource.revision + 1, updated_at=now())
        )
        await db.delete(folder)
        await db.flush()
        schedule(db)
        return {"deleted": True}

    return await store.mutate(
        db,
        owner,
        f"knowledge-folder-delete:{folder_id}",
        key,
        body.model_dump(),
        operation,
    )


def source_view(resource):
    result = store.view(resource)
    if resource.folder_id is not None:
        result["folder_id"] = resource.folder_id
    return result


async def assign(db, owner, source_id, body, key):
    from app import memories
    from app.knowledge_index import schedule

    async def operation():
        source = await store.owned(db, owner, source_id, "knowledge_source")
        store.revision(source, body.revision)
        await memories.idle(db, owner)
        if body.folder_id:
            await owned(db, owner, body.folder_id)
        if source.folder_id != body.folder_id:
            source.folder_id = body.folder_id
            source.revision += 1
            await db.flush()
            schedule(db)
        return {
            "id": source.id,
            "revision": source.revision,
            "folder_id": source.folder_id,
        }

    return await store.mutate(
        db,
        owner,
        f"knowledge-folder-assign:{source_id}",
        key,
        body.model_dump(),
        operation,
    )
