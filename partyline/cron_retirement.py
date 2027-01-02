"""What archiving a line does to its cron jobs: they are switched off and a live run is ended."""

from __future__ import annotations

from .cron_finish import finish_run
from .cron_run_queue import active_runs
from .cron_store import get_job, toggle_job


def active_run_blocker(db, conv_id: str) -> dict | None:
    """Why a line with a cron run in progress is not archived without ``stop_processes``."""
    runs = active_runs(db, "parent_conv_id", conv_id)
    if not runs:
        return None
    names = ", ".join(sorted({(get_job(db, run["job_id"]) or {}).get("name", run["job_id"]) for run in runs}))
    return {"code": "cron_run_active",
            "message": f"cron run active: {names}; wait for it, or pass stop_processes=true to stop it "
                       "as part of this retirement"}


async def switch_off(runtime, conv_id: str) -> None:
    """Disable the jobs of a line, or the job a cron subline belongs to, and end what still runs.

    The jobs stay, so a person who restores the line can enable them again.
    """
    db = runtime.db
    if not hasattr(db, "_exec"):
        return
    for row in db._exec(
            "SELECT id FROM cron_jobs WHERE enabled=1 AND (parent_conv_id=? OR subline_conv_id=?)",
            (conv_id, conv_id)).fetchall():
        toggle_job(db, row["id"], False)
    for column in ("parent_conv_id", "subline_conv_id"):
        for run in active_runs(db, column, conv_id):
            await finish_run(runtime, run["id"], "cancelled", summary="The line was archived",
                             source="cron.line_archived")
