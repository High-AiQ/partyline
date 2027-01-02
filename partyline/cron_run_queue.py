"""Run reads and the writes that start one on request, beside the scheduled claims."""

from __future__ import annotations

import time
from typing import Any

from .cron_store_runs import _has_active_run, _insert_run, _run_dict


def queue_run(db: Any, job_id: str, *, dry_run: bool = False, now: float | None = None) -> dict | None:
    """Queue a run now, or record it as skipped while another run of the job is active.

    The scheduler starts whatever is queued, so a requested run and a scheduled one take the
    same path. None when the job is gone.
    """
    ts = time.time() if now is None else now
    with db.lock, db.conn:
        db.conn.execute("BEGIN IMMEDIATE")
        job = db.conn.execute("SELECT * FROM cron_jobs WHERE id=?", (job_id,)).fetchone()
        if job is None:
            return None
        busy = _has_active_run(db.conn, job_id)
        return _insert_run(
            db.conn, job, trigger="manual", status="skipped_overlap" if busy else "queued",
            scheduled_at=ts, finished_at=ts if busy else None, dry_run=dry_run,
            summary="Skipped: previous run still active" if busy else None)


def get_run(db: Any, run_id: str) -> dict | None:
    return _run_dict(db._exec("SELECT * FROM cron_runs WHERE id=?", (run_id,)).fetchone())


def list_runs(db: Any, job_id: str, limit: int = 25) -> list[dict]:
    return [_run_dict(row) for row in db._exec(  # type: ignore[misc]
        "SELECT * FROM cron_runs WHERE job_id=? ORDER BY scheduled_at DESC, rowid DESC LIMIT ?",
        (job_id, limit)).fetchall()]


def active_runs(db: Any, column: str | None = None, value: str | None = None) -> list[dict]:
    """Queued and running runs, all of them or one job's, one parent's or one subline's."""
    if column not in (None, "job_id", "parent_conv_id", "subline_conv_id", "attachment_id"):
        raise ValueError(f"cannot select runs by {column!r}")
    where, values = (f" AND {column}=?", (value,)) if column else ("", ())
    return [_run_dict(row) for row in db._exec(  # type: ignore[misc]
        f"SELECT * FROM cron_runs WHERE status IN ('queued','running'){where} "
        "ORDER BY scheduled_at, id", values).fetchall()]


def record_notified(db: Any, run_id: str, notified: bool) -> None:
    db._exec("UPDATE cron_runs SET notified=? WHERE id=?", (int(notified), run_id))
