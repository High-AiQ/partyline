"""REST for cron runs: start, list, read and stop them, and the report a run files."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request
from pydantic import BaseModel

from . import cron_service as service
from .auth_guard import request_principal
from .cron_contracts import CronReportIn, CronRunResponse
from .cron_finish import finish_run, handle_cron_report, stop_worker
from .cron_run_queue import get_run, list_runs, queue_run
from .cron_subline import read_report
from .machine_scope import deny_unless


class RunIn(BaseModel):
    dry_run: bool = False


def run_view(run: dict) -> dict:
    return CronRunResponse.model_validate(run).model_dump()


def _run_on(db, conv_id: str, job_id: str, run_id: str) -> dict:
    job = service.job_on(db, conv_id, job_id)
    run = get_run(db, run_id)
    if run is None or run["job_id"] != job["id"]:
        raise HTTPException(404, "no such run of this cron job")
    return run


def add_run_routes(router: APIRouter, runtime, base: str, *, person, reader, manager) -> None:
    db = runtime.db

    @router.post(base + "/{job_id}/run")
    async def run_now(request: Request, conv_id: str, job_id: str, body: RunIn | None = None):
        manager(request, db, conv_id)
        service.parent_line(db, conv_id)
        job = service.job_on(db, conv_id, job_id)
        line = db.get_conversation(job["subline_conv_id"])
        if line is None or line.get("archived_at"):
            raise HTTPException(409, "this job's line is archived; enable the job to restore it")
        run = queue_run(db, job["id"], dry_run=bool(body and body.dry_run))
        if run is None:
            raise HTTPException(404, "no such cron job on this line")
        return {"run": run_view(run)}

    @router.get(base + "/{job_id}/runs")
    async def runs(request: Request, conv_id: str, job_id: str, limit: int = Query(25, ge=1, le=100)):
        reader(request, db, conv_id)
        job = service.job_on(db, conv_id, job_id)
        return {"runs": [run_view(run) for run in list_runs(db, job["id"], limit)]}

    @router.get(base + "/{job_id}/runs/{run_id}")
    async def run_detail(request: Request, conv_id: str, job_id: str, run_id: str):
        reader(request, db, conv_id)
        run = _run_on(db, conv_id, job_id, run_id)
        content = await asyncio.to_thread(read_report, db, run["job_id"], run["report_path"])
        return {"run": run_view(run), "report_content": content}

    @router.post(base + "/{job_id}/runs/{run_id}/stop")
    async def stop_run(request: Request, conv_id: str, job_id: str, run_id: str):
        principal = person(request, db, conv_id)
        run = _run_on(db, conv_id, job_id, run_id)
        ended = await finish_run(runtime, run["id"], "cancelled", summary=f"Stopped by @{principal.name}",
                                 source="api.stop_cron_run")
        if ended is None:
            raise HTTPException(409, "this run already ended")
        return {"run": run_view(ended)}

    @router.post("/api/conversations/{conv_id}/cron-report")
    async def cron_report(request: Request, conv_id: str, body: CronReportIn, background: BackgroundTasks):
        principal = request_principal(request)
        deny_unless(db, principal, conv_id, "cron_report")
        try:
            result = await handle_cron_report(runtime, principal.attachment_id, body)
        except LookupError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

        async def stop_reporter() -> None:
            # Its own task: stopping the caller drops the connection this response went out on.
            await asyncio.shield(asyncio.create_task(
                stop_worker(runtime, principal.attachment_id, "cron.reported")))

        background.add_task(stop_reporter)
        return {**result, "run": run_view(result["run"])}
