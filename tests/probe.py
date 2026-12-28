"""Test-only protected routes, so the auth pipeline can be exercised before /chat exists (M3)."""

from fastapi import APIRouter, Depends

from app.core.deps import AuthUser, current_user, require_scope

router = APIRouter(prefix="/_probe")


@router.get("/whoami")
async def whoami(user: AuthUser = Depends(current_user)) -> dict[str, object]:
    return {"id": user.id, "scopes": sorted(user.scopes)}


@router.get("/read", dependencies=[Depends(require_scope("chat:read"))])
async def read() -> dict[str, str]:
    return {"ok": "read"}


@router.post("/write", dependencies=[Depends(require_scope("chat:write"))])
async def write() -> dict[str, str]:
    return {"ok": "write"}


@router.get("/admin", dependencies=[Depends(require_scope("admin"))])
async def admin() -> dict[str, str]:
    return {"ok": "admin"}
