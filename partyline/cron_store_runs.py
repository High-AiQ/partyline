"""Run claiming, completion, crash reconciliation, pruning, and wakeup queries for cron jobs."""

from __future__ import annotations

import json
import time
from typing import Any
import uuid

from .cron_contracts import INFRA_FAILURE_STATUSES, TERMINAL_RUN_STATUSES
from .cron_expr import next_run_after

_ACTIVE_STATUSES = ("queued", "running")
_DEFAULT_RETRY_DELAY = 60.0
_ERROR_STATUSES = frozenset({"fail", "timed_out", "interrupted"})
_ELIGIBLE_RETRY_FROM = (
    "FROM cron_runs r JOIN cron_jobs j ON j.id = r.job_id "
    "WHERE r.status IN ('timed_out','interrupted') AND r.dry_run=0 "
    "AND r.retry_after IS NOT NULL AND j.enabled=1 AND j.approved=1 "
    "AND r.attempt <= j.max_retries"
)


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


def _dumps(value: Any) -> str:
    return json.dumps(value, allow_nan=False, separators=(",", ":"))


def _run_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    record = dict(row)
    record["dry_run"] = bool(record.get("dry_run"))
    record["notified"] = bool(record.get("notified"))
    record["data"] = _loads(record.get("data_json"), None)
    record["findings"] = _loads(record.get("findings_json"), [])
    return record


def _last_heard(conn: Any, job: Any) -> str | None:
    """The status people last heard: a failure still waiting for its retry was never announced."""
    held = conn.execute("SELECT previous_status FROM cron_runs WHERE id=? AND retry_after IS NOT NULL",
                        (job["last_run_id"],)).fetchone()
    return held["previous_status"] if held else job["last_run_status"]


def _insert_run(
    conn: Any,
    job: Any,
    *,
    trigger: str, status: str, scheduled_at: float,
    attempt: int = 1, finished_at: float | None = None,
    summary: str | None = None, dry_run: bool = False,
) -> dict[str, Any]:
    rid = uuid.uuid4().hex
    conn.execute(
        """INSERT INTO cron_runs(
            id, job_id, parent_conv_id, subline_conv_id, trigger, dry_run, attempt,
            status, previous_status, summary, scheduled_at, finished_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            rid, job["id"], job["parent_conv_id"], job["subline_conv_id"], trigger, int(dry_run),
            attempt, status, _last_heard(conn, job), summary, scheduled_at, finished_at,
        ),
    )
    return _run_dict(conn.execute("SELECT * FROM cron_runs WHERE id=?", (rid,)).fetchone())  # type: ignore[return-value]


def _has_active_run(conn: Any, job_id: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM cron_runs WHERE job_id=? AND status IN (?,?) LIMIT 1",
        (job_id, *_ACTIVE_STATUSES),
    ).fetchone() is not None


def _retry_deadline(job: Any, run: Any, status: str, now: float, delay: float) -> float | None:
    if status not in INFRA_FAILURE_STATUSES or run["dry_run"] or job is None:
        return None
    if not (job["enabled"] and job["approved"]) or run["attempt"] > job["max_retries"]:
        return None
    return now + delay * (2 ** (run["attempt"] - 1))


def claim_due_jobs(db: Any, now: float) -> list[dict[str, Any]]:
    """Atomically claim due scheduled jobs and pending infra retries, enforcing skip overlap."""
    claimed: list[dict[str, Any]] = []
    with db.lock, db.conn:
        db.conn.execute("BEGIN IMMEDIATE")
        retries = db.conn.execute(
            f"SELECT r.* {_ELIGIBLE_RETRY_FROM} AND r.retry_after <= ? ORDER BY r.retry_after, r.id",
            (now,),
        ).fetchall()
        for run in retries:
            # A dry run tells nobody, so it only postpones a retry that still has news to bring.
            if db.conn.execute(
                    "UPDATE cron_runs SET retry_after=? WHERE id=? AND EXISTS(SELECT 1 FROM cron_runs a "
                    "WHERE a.job_id=? AND a.dry_run=1 AND a.status IN (?,?))",
                    (now + _DEFAULT_RETRY_DELAY, run["id"], run["job_id"], *_ACTIVE_STATUSES)).rowcount:
                continue
            job = db.conn.execute("SELECT * FROM cron_jobs WHERE id=?", (run["job_id"],)).fetchone()
            if _has_active_run(db.conn, job["id"]):
                _insert_run(
                    db.conn, job, trigger="retry", status="skipped_overlap",
                    scheduled_at=run["retry_after"], attempt=run["attempt"] + 1,
                    finished_at=now, summary="Skipped retry: previous run still active",
                )
                # The active run stands in for the retry, or a frequent schedule would never use them up.
                db.conn.execute("UPDATE cron_runs SET attempt=MAX(attempt,?) "
                                "WHERE job_id=? AND status IN (?,?)",
                                (run["attempt"] + 1, job["id"], *_ACTIVE_STATUSES))
            else:
                claimed.append(_insert_run(
                    db.conn, job, trigger="retry", status="queued",
                    scheduled_at=run["retry_after"], attempt=run["attempt"] + 1))
            # Cleared last: while it is set, the run above is judged against what people heard.
            db.conn.execute("UPDATE cron_runs SET retry_after=NULL WHERE id=?", (run["id"],))

        due_jobs = db.conn.execute(
            """SELECT * FROM cron_jobs
               WHERE enabled=1 AND approved=1 AND next_run_at IS NOT NULL AND next_run_at <= ?
               ORDER BY next_run_at, id""",
            (now,),
        ).fetchall()
        for job in due_jobs:
            next_at = next_run_after(job["schedule"], job["timezone"], now)
            db.conn.execute(
                "UPDATE cron_jobs SET next_run_at=?, updated_at=? WHERE id=?",
                (next_at, now, job["id"]),
            )
            if _has_active_run(db.conn, job["id"]):
                _insert_run(
                    db.conn, job, trigger="schedule", status="skipped_overlap",
                    scheduled_at=job["next_run_at"], finished_at=now,
                    summary="Skipped: previous run still active",
                )
                continue
            claimed.append(_insert_run(
                db.conn, job, trigger="schedule", status="queued",
                scheduled_at=job["next_run_at"],
            ))
    return claimed


def mark_run_started(
    db: Any, run_id: str, *, attachment_id: str | None = None, now: float | None = None
) -> dict[str, Any] | None:
    """Transition a queued run to running."""
    ts = time.time() if now is None else now
    with db.lock, db.conn:
        db.conn.execute("BEGIN IMMEDIATE")
        cur = db.conn.execute(
            "UPDATE cron_runs SET status='running', started_at=?, attachment_id=? "
            "WHERE id=? AND status='queued'",
            (ts, attachment_id, run_id),
        )
        if cur.rowcount == 0:
            return None
        row = db.conn.execute("SELECT * FROM cron_runs WHERE id=?", (run_id,)).fetchone()
    return _run_dict(row)


def complete_run(
    db: Any,
    run_id: str,
    status: str,
    *,
    summary: str | None = None,
    report_path: str | None = None,
    data: dict[str, Any] | None = None,
    findings: list[Any] | None = None,
    state: dict[str, Any] | None = None,
    notified: bool | None = None,
    error_reason: str | None = None,
    retry_delay_seconds: float = _DEFAULT_RETRY_DELAY,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Finalize a run, update its job summary/cursor, and schedule infra-only retry if eligible."""
    if status not in TERMINAL_RUN_STATUSES:
        raise ValueError(f"invalid terminal run status {status!r}")
    ts = time.time() if now is None else now
    data_json = None if data is None else _dumps(data)
    findings_json = None if findings is None else _dumps(
        [f.model_dump() if hasattr(f, "model_dump") else f for f in findings]
    )
    with db.lock, db.conn:
        db.conn.execute("BEGIN IMMEDIATE")
        run = db.conn.execute("SELECT * FROM cron_runs WHERE id=?", (run_id,)).fetchone()
        if run is None or run["status"] not in _ACTIVE_STATUSES:
            return None
        job = db.conn.execute("SELECT * FROM cron_jobs WHERE id=?", (run["job_id"],)).fetchone()
        prev = run["previous_status"]  # recorded at insert; None means nobody heard of any run yet
        retry_after = _retry_deadline(job, run, status, ts, retry_delay_seconds)
        notified_val = run["notified"] if notified is None else int(bool(notified))
        cur = db.conn.execute(
            """UPDATE cron_runs SET status=?, summary=?, report_path=?, data_json=?,
               findings_json=?, notified=?, finished_at=?, retry_after=?, error_reason=?
               WHERE id=? AND status IN (?,?)""",
            (
                status, summary, report_path, data_json, findings_json,
                notified_val, ts, retry_after, error_reason, run_id, *_ACTIVE_STATUSES,
            ),
        )
        if cur.rowcount == 0:
            return None
        if job is not None and not run["dry_run"] and status != "skipped_overlap":
            failures, last_success = job["consecutive_failures"], job["last_success_at"]
            if status == "success":
                failures, last_success = 0, ts
            elif status in _ERROR_STATUSES:
                failures += 1
            new_report = job["last_report_path"] if report_path is None else report_path
            new_state = job["state_json"] if state is None else _dumps(state)
            db.conn.execute(
                """UPDATE cron_jobs SET last_run_id=?, last_run_status=?, last_success_at=?,
                   last_report_path=?, consecutive_failures=?, state_json=?, updated_at=?
                   WHERE id=?""",
                (run_id, status, last_success, new_report, failures, new_state, ts, job["id"]),
            )
        updated = db.conn.execute("SELECT * FROM cron_runs WHERE id=?", (run_id,)).fetchone()
    result = _run_dict(updated)
    assert result is not None
    result["status_changed"] = prev is None or status != prev
    return result


def reconcile_interrupted_runs(
    db: Any, now: float, *, retry_delay_seconds: float = _DEFAULT_RETRY_DELAY
) -> list[dict[str, Any]]:
    """Mark any active runs left over across restart as interrupted and schedule eligible retries."""
    reconciled: list[dict[str, Any]] = []
    with db.lock, db.conn:
        db.conn.execute("BEGIN IMMEDIATE")
        active = db.conn.execute(
            "SELECT * FROM cron_runs WHERE status IN (?,?) ORDER BY scheduled_at, id",
            _ACTIVE_STATUSES,
        ).fetchall()
        for run in active:
            job = db.conn.execute("SELECT * FROM cron_jobs WHERE id=?", (run["job_id"],)).fetchone()
            prev = run["previous_status"]
            retry_after = _retry_deadline(job, run, "interrupted", now, retry_delay_seconds)
            reason = run["error_reason"] or "server restarted while run was active"
            db.conn.execute(
                """UPDATE cron_runs SET status='interrupted', finished_at=?,
                   retry_after=?, error_reason=? WHERE id=?""",
                (now, retry_after, reason, run["id"]),
            )
            if job is not None and not run["dry_run"]:
                db.conn.execute(
                    """UPDATE cron_jobs SET last_run_id=?, last_run_status='interrupted',
                       consecutive_failures=consecutive_failures+1, updated_at=? WHERE id=?""",
                    (run["id"], now, job["id"]),
                )
            row = db.conn.execute("SELECT * FROM cron_runs WHERE id=?", (run["id"],)).fetchone()
            record = _run_dict(row)
            assert record is not None
            record["status_changed"] = prev is None or prev != "interrupted"
            reconciled.append(record)
    return reconciled


def prune_old_runs(
    db: Any, job_id: str, *, max_runs: int = 100, max_age_days: int = 90, now: float | None = None
) -> int:
    """Prune old terminal runs for a job, preserving active runs and pending retries."""
    ts = time.time() if now is None else now
    cutoff = ts - (max_age_days * 86_400)
    with db.lock, db.conn:
        db.conn.execute("BEGIN IMMEDIATE")
        c1 = db.conn.execute(
            "DELETE FROM cron_runs WHERE job_id=? AND status NOT IN (?,?) "
            "AND retry_after IS NULL AND scheduled_at < ?",
            (job_id, *_ACTIVE_STATUSES, cutoff),
        )
        c2 = db.conn.execute(
            "DELETE FROM cron_runs WHERE job_id=? AND status NOT IN (?,?) "
            "AND retry_after IS NULL AND id NOT IN ("
            "SELECT id FROM cron_runs WHERE job_id=? ORDER BY scheduled_at DESC, id DESC LIMIT ?)",
            (job_id, *_ACTIVE_STATUSES, job_id, max(0, max_runs)),
        )
    return c1.rowcount + c2.rowcount


def next_wakeup_at(db: Any) -> float | None:
    """Return earliest scheduled run or retry deadline so the scheduler sleeps without polling."""
    with db.lock:
        job_row = db.conn.execute(
            "SELECT MIN(next_run_at) FROM cron_jobs "
            "WHERE enabled=1 AND approved=1 AND next_run_at IS NOT NULL"
        ).fetchone()
        retry_row = db.conn.execute(f"SELECT MIN(r.retry_after) {_ELIGIBLE_RETRY_FROM}").fetchone()
    candidates = [v for v in (job_row[0], retry_row[0]) if v is not None]
    return min(candidates) if candidates else None
