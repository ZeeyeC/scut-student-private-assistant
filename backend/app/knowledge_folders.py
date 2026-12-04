"""Owner-scoped virtual folders. File contents and paths stay with the source."""

from fastapi import HTTPException
from sqlalchemy import select, text, update

from app import store
from app.db import Folder, Resource, now
from app.knowledge_contracts import FolderCreate, FolderTarget, PlannedFolder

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


async def insert_folder(db, owner, body):
    folder = Folder(owner_id=owner, **body.model_dump())
    db.add(folder)
    await db.flush()
    return folder


async def create(db, owner, body, key):
    async def operation():
        folders = await all_folders(db, owner)
        if len(folders) >= MAX_FOLDERS:
            raise HTTPException(422, "最多创建 200 个文件夹")
        if body.parent_id:
            await owned(db, owner, body.parent_id)
        folder = await insert_folder(db, owner, body)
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


def source_view(resource, enrichment=None):
    result = store.view(resource)
    if resource.folder_id is not None:
        result["folder_id"] = resource.folder_id
    if enrichment is not None:
        result["data"] = {**result["data"], **enrichment}
    return result


async def assign(db, owner, source_id, body, key):
    from app import memories
    from app.knowledge_index import update_document_organization

    async def operation():
        source = await store.owned(db, owner, source_id, "knowledge_source")
        store.revision(source, body.revision)
        await memories.idle(db, owner)
        if body.folder_id:
            await owned(db, owner, body.folder_id)
        await update_document_organization(db, source, body.folder_id, source.data.get("tags", []))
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


async def organization_preview(db, owner, plan, selected_folder):
    if isinstance(plan, FolderCreate):
        parent = FolderTarget(folder_id=plan.parent_id) if plan.parent_id else None
        new_folders = [PlannedFolder(ref="folder", name=plan.name, parent=parent, scope_type=plan.scope_type)]
        moves = []
    else:
        new_folders, moves = plan.new_folders, plan.moves

    folders = await all_folders(db, owner)
    if len(folders) + len(new_folders) > MAX_FOLDERS:
        raise HTTPException(422, "最多创建 200 个文件夹")
    allowed = await subtree(db, owner, selected_folder) if selected_folder else None
    if selected_folder and not allowed:
        raise HTTPException(404, "本轮选用的文件夹已移除")

    planned_paths = {}

    def target_path(target):
        if target is None:
            if allowed is not None:
                raise HTTPException(422, "目标必须位于本轮选用的文件夹中")
            return None
        if target.new_folder_ref is not None:
            if target.new_folder_ref not in planned_paths:
                raise HTTPException(422, "请先列出引用的新文件夹，再列出其子文件夹或移动操作")
            return planned_paths[target.new_folder_ref]
        if target.folder_id not in folders or (allowed is not None and target.folder_id not in allowed):
            raise HTTPException(404, "找不到目标文件夹，或目标不在本轮选用范围内")
        return view(folders[target.folder_id], folders)["path"]

    folder_rows = []
    for folder in new_folders:
        if folder.ref in planned_paths:
            raise HTTPException(422, "新建文件夹的引用必须唯一")
        parent_path = target_path(folder.parent)
        path = f"{parent_path} / {folder.name}" if parent_path else folder.name
        planned_paths[folder.ref] = path
        folder_rows.append({**folder.model_dump(mode="json"), "path": path})

    moved_ids = set()
    move_rows = []
    for move in moves:
        if move.document_id in moved_ids:
            raise HTTPException(422, "同一份资料只能在整理方案中出现一次")
        moved_ids.add(move.document_id)
        source = await store.owned(db, owner, move.document_id, "knowledge_source")
        store.revision(source, move.revision)
        if allowed is not None and source.folder_id not in allowed:
            raise HTTPException(404, "资料不在本轮选用的文件夹中")
        from_path = view(folders[source.folder_id], folders)["path"] if source.folder_id else None
        tags_before = source.data.get("tags", [])
        tags_after = list(dict.fromkeys([*tags_before, *move.tags]))
        if len(tags_after) > 20:
            raise HTTPException(422, "每份资料最多保留 20 个标签")
        target = move.destination
        move_rows.append({
            "document_id": source.id,
            "revision": source.revision,
            "title": source.data.get("title") or source.data.get("filename") or "资料",
            "from_folder_id": source.folder_id,
            "from_path": from_path,
            "to_path": target_path(target),
            "destination": target.model_dump(mode="json") if target else None,
            "tags_before": tags_before,
            "tags_after": tags_after,
        })

    return {"new_folders": folder_rows, "moves": move_rows}


async def apply_organization(db, owner, preview):
    from app.knowledge_index import update_document_organization

    created = {}

    def resolve(target):
        if target is None:
            return None
        if target["new_folder_ref"] is not None:
            return created[target["new_folder_ref"]]["id"]
        return target["folder_id"]

    for row in preview["new_folders"]:
        body = FolderCreate(name=row["name"], parent_id=resolve(row["parent"]), scope_type=row["scope_type"])
        folder = await insert_folder(db, owner, body)
        created[row["ref"]] = {"id": folder.id, "path": row["path"]}

    moved = []
    for row in preview["moves"]:
        source = await store.owned(db, owner, row["document_id"], "knowledge_source")
        folder_id = resolve(row["destination"])
        await update_document_organization(db, source, folder_id, row["tags_after"])
        moved.append({"document_id": source.id, "folder_id": folder_id, "revision": source.revision})

    return {"created_folders": list(created.values()), "organized_documents": moved}
