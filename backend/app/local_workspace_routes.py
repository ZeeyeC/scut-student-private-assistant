"""Local-only routes for managing explicitly authorized homework directories."""

from fastapi import APIRouter, Depends, Header, HTTPException, Request

from app import local_workspace, memories, store
from app.db import Resource


def local_workspace_router(get_db, current_user):
    router = APIRouter(prefix="/api/local/workspaces")

    @router.get("", response_model=local_workspace.LocalWorkspaceSettings)
    async def get_workspaces(user=Depends(current_user), db=Depends(get_db)):
        return local_workspace.view(
            await local_workspace.preferences(db, str(user.id))
        )

    @router.put("", response_model=local_workspace.LocalWorkspaceSettings)
    async def update_workspaces(
        body: local_workspace.LocalWorkspaceSettings,
        request: Request,
        key: str = Header(alias="Idempotency-Key"),
        user=Depends(current_user),
        db=Depends(get_db),
    ):
        owner = str(user.id)
        config = request.app.state.config

        async def save():
            resource = await local_workspace.preferences(db, owner)
            current = local_workspace.view(resource)
            if current.revision != body.revision:
                raise HTTPException(409, "授权作业目录配置已更改，请刷新后重试")
            if any(
                run.data["status"] in memories.BUSY
                for run in await store.rows(db, owner, "agent_run")
            ):
                raise HTTPException(409, "助手正在运行或等待批准，请结束后修改授权目录")
            normalized = local_workspace.normalize_directories(body.directories, config)
            data = {"directories": normalized}
            if resource is None:
                resource = Resource(
                    id=local_workspace.settings_id(owner),
                    owner_id=owner,
                    kind="local_workspace_settings",
                    revision=1,
                    data=data,
                )
                db.add(resource)
            else:
                resource.data = data
                resource.revision += 1
            return local_workspace.view(resource).model_dump(mode="json")

        return await store.mutate(
            db,
            owner,
            "local-workspace-settings",
            key,
            body.model_dump(mode="json"),
            save,
        )

    return router
