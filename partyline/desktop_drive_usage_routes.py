"""Desktop Drive accounting is visible only to the person sharing the device."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError

from .desktop_drive_usage import RateTable, clear_usage, save_rates, session_usage, usage_summary

Window = Literal["today", "7d", "30d"]


def usage_router(hub, human):
    router = APIRouter(prefix="/api/desktop/usage")

    def summary(owner, window):
        db = hub.runtime.db
        active = hub.active
        current = (session_usage(db, owner, active.id)
                   if active and active.owner.user_id == owner else None)
        return {**usage_summary(db, owner, window), "session": current}

    @router.get("")
    async def listing(request: Request, window: Window = "7d"):
        return summary(human(request).user_id, window)

    @router.put("/rates")
    async def update(request: Request, window: Window = "7d"):
        owner = human(request).user_id
        try:
            body = RateTable.model_validate_json(await request.body())
        except ValidationError as exc:
            # Avoid echoing non-finite numbers in a JSON validation error.
            raise HTTPException(422, "Invalid desktop model rates") from exc
        save_rates(hub.runtime.db, owner, body)
        hub.changed(owner)
        return summary(owner, window)

    @router.delete("")
    async def reset(request: Request):
        owner = human(request).user_id
        clear_usage(hub.runtime.db, owner)
        hub.changed(owner)
        return {"ok": True}

    return router
