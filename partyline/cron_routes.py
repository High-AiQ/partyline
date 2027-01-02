"""REST for a line's cron jobs: list, create, import, preview, change, approve and delete."""

from __future__ import annotations

import time
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import cron_service as service, cron_store as store
from .auth_guard import request_principal
from .contracts import OkResponse
from .cron_contracts import (
    CronApprovalResponse, CronJobIn, CronJobPatch, CronJobResponse, export_job_config, import_job_config,
)
from .cron_expr import default_timezone_name, preview_next_runs
from .cron_run_routes import add_run_routes
from .hierarchy import lead_attachment
from .machine_scope import deny_unless, is_human

BASE = "/api/conversations/{conv_id}/crons"


class ImportIn(BaseModel):
    raw: str = Field(max_length=100_000)
    format: Literal["auto", "yaml", "json"] = "auto"
    create: bool = False


class PreviewIn(BaseModel):
    schedule: str = Field(max_length=200)
    timezone: str | None = Field(default=None, max_length=100)
    count: int = Field(default=5, ge=1, le=50)


class ToggleIn(BaseModel):
    enabled: bool


def person(request: Request, db, conv_id: str):
    principal = request_principal(request)
    if not is_human(principal):
        raise HTTPException(403, "only a person may do this to a cron job")
    if db.get_conversation(conv_id) is None:
        raise HTTPException(404)
    return principal


def reader(request: Request, db, conv_id: str):
    """People, and the captains that can already read this line."""
    principal = request_principal(request)
    deny_unless(db, principal, conv_id, "read")
    if not is_human(principal) and not principal.is_lead:
        raise HTTPException(403, "cron jobs are managed by people and captains")
    return principal


def manager(request: Request, db, conv_id: str):
    principal = request_principal(request)
    deny_unless(db, principal, conv_id, "cron_manage")
    return principal


def job_view(job: dict) -> dict:
    return CronJobResponse.model_validate(job).model_dump()


def _pending(row: dict) -> JSONResponse:
    return JSONResponse(status_code=202, content={
        "status": "pending_approval",
        "pending_approval": CronApprovalResponse.model_validate(row).model_dump()})


def cron_router(runtime) -> APIRouter:
    router = APIRouter()
    db = runtime.db

    @router.get(BASE)
    async def list_jobs(request: Request, conv_id: str):
        reader(request, db, conv_id)
        return {"has_captain": lead_attachment(db, conv_id) is not None,
                "default_timezone": default_timezone_name(),
                "jobs": [job_view(job) for job in store.list_jobs(db, conv_id)],
                "pending_approvals": [CronApprovalResponse.model_validate(row)
                                      for row in store.list_approvals(db, conv_id)]}

    @router.post(BASE, status_code=201)
    async def create_job(request: Request, conv_id: str, body: CronJobIn):
        principal = manager(request, db, conv_id)
        if not is_human(principal):
            return _pending(await service.propose(runtime, conv_id, principal, data=body))
        return job_view(await service.create(runtime, conv_id, body, principal))

    @router.post(BASE + "/import")
    async def import_job(request: Request, conv_id: str, body: ImportIn):
        principal = person(request, db, conv_id)
        try:
            parsed = import_job_config(body.raw, body.format)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if body.create:
            return {"job": job_view(await service.create(runtime, conv_id, parsed, principal))}
        return {"job": parsed.model_dump()}

    @router.post(BASE + "/preview")
    async def preview(request: Request, conv_id: str, body: PreviewIn):
        reader(request, db, conv_id)
        try:
            runs = preview_next_runs(
                body.schedule, body.timezone or default_timezone_name(), time.time(), body.count)
        except ValueError as exc:
            return {"valid": False, "next_runs": [], "error": str(exc)}
        return {"valid": True, "next_runs": runs, "error": None}

    @router.put(BASE + "/{job_id}")
    async def update_job(request: Request, conv_id: str, job_id: str, body: CronJobPatch):
        principal = manager(request, db, conv_id)
        service.parent_line(db, conv_id)
        job = service.job_on(db, conv_id, job_id)
        if not is_human(principal):
            return _pending(await service.propose(runtime, conv_id, principal, job=job, patch=body))
        return job_view(await service.update(runtime, job, body))

    @router.post(BASE + "/{job_id}/toggle")
    async def toggle_job(request: Request, conv_id: str, job_id: str, body: ToggleIn):
        manager(request, db, conv_id)
        return job_view(await service.toggle(runtime, service.job_on(db, conv_id, job_id), body.enabled))

    @router.delete(BASE + "/{job_id}", response_model=OkResponse)
    async def delete_job(request: Request, conv_id: str, job_id: str):
        principal = person(request, db, conv_id)
        await service.delete(runtime, service.job_on(db, conv_id, job_id), principal)
        return {"ok": True}

    @router.get(BASE + "/{job_id}/export")
    async def export_job(request: Request, conv_id: str, job_id: str,
                         format: Literal["yaml", "json"] = "yaml"):
        reader(request, db, conv_id)
        return {"format": format, "content": export_job_config(service.job_on(db, conv_id, job_id), format)}

    @router.post(BASE + "/approvals/{approval_id}/approve")
    async def approve(request: Request, conv_id: str, approval_id: str):
        principal = person(request, db, conv_id)
        return {"approved": True,
                "job": job_view(await service.approve(runtime, conv_id, approval_id, principal))}

    @router.delete(BASE + "/approvals/{approval_id}")
    async def decline(request: Request, conv_id: str, approval_id: str):
        await service.decline(runtime, conv_id, approval_id, person(request, db, conv_id))
        return {"ok": True, "declined": True}

    add_run_routes(router, runtime, BASE, person=person, reader=reader, manager=manager)
    return router
