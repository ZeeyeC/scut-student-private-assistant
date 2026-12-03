from fastapi import APIRouter, Depends, Header, HTTPException, Request

from app import external_mcp, memories, store
from app.db import Resource


def external_mcp_router(get_db, current_user):
    router = APIRouter(prefix="/api/local/external-mcp")

    @router.get("", response_model=external_mcp.ExternalMcpSettings)
    async def settings(request: Request, user=Depends(current_user), db=Depends(get_db)):
        return external_mcp.view(
            await external_mcp.preferences(db, str(user.id)),
            request.app.state.config.settings_file,
        )

    @router.put("", response_model=external_mcp.ExternalMcpSettings)
    async def update(
        body: external_mcp.ExternalMcpSettings,
        request: Request,
        key: str = Header(alias="Idempotency-Key"),
        user=Depends(current_user),
        db=Depends(get_db),
    ):
        owner = str(user.id)
        settings_file = request.app.state.config.settings_file

        async def save():
            resource = await external_mcp.preferences(db, owner)
            current = external_mcp.view(resource, settings_file)
            if current.revision != body.revision:
                raise HTTPException(409, "外部扩展配置已更改，请刷新后重试")
            if any(
                run.data["status"] in memories.BUSY
                for run in await store.rows(db, owner, "agent_run")
            ):
                raise HTTPException(409, "助手正在运行或等待批准，请结束后修改外部扩展")
            data = body.model_dump(mode="json", exclude={"revision"})
            saved = body.model_copy(update={"revision": current.revision + 1})
            if body.enabled:
                data["device_binding"] = external_mcp.enable_on_device(
                    settings_file, owner, saved,
                )
            if resource is None:
                resource = Resource(
                    id=external_mcp.settings_id(owner),
                    owner_id=owner,
                    kind="external_mcp_settings",
                    revision=1,
                    data=data,
                )
                db.add(resource)
            else:
                resource.data = data
                resource.revision += 1
            return saved.model_dump(mode="json")

        return await store.mutate(db, owner, "external-mcp-settings", key, body.model_dump(), save)

    return router
