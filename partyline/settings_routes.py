"""REST routes for instance-wide settings."""

import time

from fastapi import APIRouter, HTTPException, Request

from .desktop_drive_settings import DriveSettings, local_realtime_targets
from .auth_guard import request_principal
from .compaction_limit import SETTING as MAX_COMPACTIONS, global_limit
from .global_prose_delivery import push_global_prose
from .settings_contracts import GlobalProseIn, GlobalProseResponse, MaxCompactionsIn
from .orchestrator_contracts import AutoCleanIn
from .review_environments import Environments
from .review_env_operations import ReviewEnvOperation, operate


def settings_router(runtime) -> APIRouter:
    router = APIRouter()

    @router.get("/api/settings/desktop-drive")
    async def drive_settings(request: Request):
        _require_human(request)
        settings = DriveSettings.load(runtime.db, request_principal(request).user_id)
        states = None
        if screen_hub := getattr(runtime, "screen_hub", None):
            states = await screen_hub.drive.realtime_supervisor.refresh_states(
                local_realtime_targets(settings)
            )
        return settings.listing(runtime.db, realtime_states=states)

    @router.put("/api/settings/desktop-drive")
    async def save_drive_settings(request: Request, body: DriveSettings):
        _require_human(request)
        owner = request_principal(request).user_id
        body.save(runtime.db, owner)
        states = None
        if screen_hub := getattr(runtime, "screen_hub", None):
            active = screen_hub.drive.active
            if active and active.owner.user_id == owner:
                if (active.realtime_stt_model != body.realtime_stt_model
                        or active.realtime_stt_streaming != body.realtime_stt_streaming):
                    await active.audio_stream.close()
                    active.realtime_stt_model = body.realtime_stt_model
                    active.realtime_stt_streaming = body.realtime_stt_streaming
                screen_hub.drive.changed(owner)
            states = await screen_hub.drive.realtime_supervisor.refresh_states(
                local_realtime_targets(body)
            )
        return body.listing(runtime.db, realtime_states=states)

    @router.get("/api/settings/global_prose", response_model=GlobalProseResponse)
    def get_global_prose(request: Request):
        _require_human(request)
        return {"value": runtime.db.get_setting("global_prose")}

    @router.put("/api/settings/global_prose", response_model=GlobalProseResponse)
    async def put_global_prose(request: Request, body: GlobalProseIn):
        _require_human(request)
        previous = runtime.db.get_setting("global_prose")
        updated = runtime.db.set_setting("global_prose", body.value)
        if updated != previous:
            await push_global_prose(runtime, previous, updated)
        return {"value": updated}

    @router.get("/api/settings/auto_clean_task_history", response_model=AutoCleanIn)
    def get_auto_clean(request: Request):
        _require_human(request)
        return {"enabled": runtime.db.get_setting("auto_clean_task_history") == "true"}

    @router.put("/api/settings/auto_clean_task_history", response_model=AutoCleanIn)
    def put_auto_clean(request: Request, body: AutoCleanIn):
        _require_human(request)
        runtime.db.set_setting("auto_clean_task_history", "true" if body.enabled else "false")
        return body

    @router.get("/api/settings/max_compactions", response_model=MaxCompactionsIn)
    def get_max_compactions(request: Request):
        _require_human(request)
        return {"value": global_limit(runtime.db)}

    @router.put("/api/settings/max_compactions", response_model=MaxCompactionsIn)
    def put_max_compactions(request: Request, body: MaxCompactionsIn):
        _require_human(request)
        runtime.db.set_setting(MAX_COMPACTIONS, str(body.value))
        return body

    @router.get("/api/settings/review-environments", response_model=Environments)
    def get_review_environments(request: Request):
        _require_human(request)
        rows = runtime.db._exec("SELECT * FROM review_environments ORDER BY repository, subpath").fetchall()
        return {"entries": [dict(row) for row in rows]}

    @router.put("/api/settings/review-environments", response_model=Environments)
    def put_review_environments(request: Request, body: Environments):
        _require_human(request)
        with runtime.db.lock, runtime.db.conn:
            old = {(row['repository'], row['subpath']): dict(row) for row in
                   runtime.db.conn.execute("SELECT * FROM review_environments")}
            runtime.db.conn.execute("DELETE FROM review_environments")
            for entry in body.entries:
                previous = old.get((entry.repository, entry.subpath))
                unchanged = (previous and previous['setup_command'] == entry.setup_command
                             and previous['test_command'] == entry.test_command)
                who = previous['set_by'] if unchanged else request_principal(request).name
                when = previous['set_at'] if unchanged else time.time()
                runtime.db.conn.execute("INSERT INTO review_environments VALUES(?,?,?,?,?,?)",
                                        (entry.repository, entry.subpath, entry.setup_command,
                                         entry.test_command, who, when))
        return get_review_environments(request)

    @router.post("/api/conversations/{conv_id}/review-environment")
    async def review_environment(request: Request, conv_id: str, body: ReviewEnvOperation):
        return await operate(runtime, request_principal(request), conv_id, body)

    def _require_human(request: Request) -> None:
        if request_principal(request).kind != "user":
            raise HTTPException(403, "only people can change instance settings")

    return router
