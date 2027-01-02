"""The one way a cron run ends, whatever ended it.

A report, a timeout, a missing report, a stop by a person and a failed start all close a run
here. ``complete_run`` decides the race: only the caller that moved the run to its final
status goes on to notify, wake and stop, so nobody is told twice. The run is final before its
process is stopped, or that exit would look like a run that never reported.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os

from . import cron_subline
from .contracts import ConversationsChangedEvent
from .cron_contracts import CronReportIn
from .cron_run_queue import active_runs, get_run, record_notified
from .cron_store import complete_run, get_job, prune_old_runs, should_notify, should_wake
from .hierarchy import lead_attachment
from .mention_relay import LIVE, live_manager, post_private
from .notification_types import NotificationEvent
from .notifications import dispatch_notification
from .system_notice import post_system_notice

logger = logging.getLogger(__name__)
SEVERITY = {"success": "info", "warning": "warning", "fail": "error", "timed_out": "error",
            "interrupted": "error"}
SUMMARY_CHARS = 700
DETAIL_CHARS = 1500
# A process that is still starting holds its own lifecycle lock; the scheduler cancels that start.
STOP_WAIT_SECONDS = 10.0


def _plain(text: object, limit: int) -> str:
    """Text a run wrote, clipped and unable to address anyone on the line it is posted to."""
    cleaned = str(text).strip().replace("@", "＠")
    return cleaned if len(cleaned) <= limit else cleaned[:limit - 1].rstrip() + "…"


def _compact(value: object) -> str:
    return _plain(json.dumps(value, ensure_ascii=False, separators=(",", ":")), DETAIL_CHARS)


def _duration(run: dict) -> float | None:
    if run["started_at"] is None or run["finished_at"] is None:
        return None
    return round(max(0.0, run["finished_at"] - run["started_at"]), 1)


def captain_summary(job: dict, run: dict, notified: bool) -> str:
    dry = " (dry run)" if run["dry_run"] else ""
    lines = [
        f"⏱ cron «{_plain(job['name'], 80)}» finished: {run['status']}{dry}",
        f"run_id: {run['id']}",
        f"status_changed: {str(run['status_changed']).lower()} "
        f"(previous: {run['previous_status'] or 'none'})",
        f"consecutive_failures: {job['consecutive_failures']}",
        f"duration_s: {_duration(run)}",
        f"notified: {str(notified).lower()}",
    ]
    if run["error_reason"]:
        lines.append(f"error_reason: {_plain(run['error_reason'], 300)}")
    if run["report_path"]:
        lines.append(f"report_path: {_plain(run['report_path'], 500)}")
    if run["data"]:
        lines.append(f"data: {_compact(run['data'])}")
    if run["findings"]:
        lines.append(f"findings: {_compact(run['findings'])}")
    return "\n".join([*lines, f"summary: {_plain(run['summary'] or 'none', SUMMARY_CHARS)}"])


async def _notify(db, job: dict, run: dict) -> bool:
    parent = db.get_conversation(job["parent_conv_id"]) or {}
    try:
        result = await dispatch_notification(db, job["parent_conv_id"], NotificationEvent(
            title=f"{job['name']}: {run['status'].replace('_', ' ')}",
            message=(run["summary"] or run["error_reason"] or run["status"])[:4000],
            severity=SEVERITY[run["status"]], line=parent.get("name") or "",
            conv_id=job["parent_conv_id"], source="cron", status=run["status"],
            group=f"cron:{job['id']}", deep_link=f"/#/c/{job['subline_conv_id']}",
            data={"job_id": job["id"], "run_id": run["id"],
                  "consecutive_failures": job["consecutive_failures"]}))
    except Exception:
        logger.exception("push notification for cron run %s failed", run["id"])
        return False
    return bool(result.get("notified"))


async def _wake(runtime, job: dict, run: dict, notified: bool) -> bool:
    """Post the result on the parent line; True when its captain was rung now.

    A captain that is not running gets the same message on its cursor, so it is delivered when
    somebody brings it back.
    """
    parent = job["parent_conv_id"]
    body = captain_summary(job, run, notified)
    captain = live_manager(runtime, parent)
    lead = captain or lead_attachment(runtime.db, parent)
    if lead is None:
        await post_system_notice(runtime, parent, body)
        return False
    await post_private(
        runtime, parent, "system", "system", f"@{captain['name']} {body}" if captain else body,
        audience=lead["id"], source=(run["attachment_id"], job["subline_conv_id"]))
    return captain is not None


async def settle(runtime, run: dict, *, override: bool | None = None) -> dict:
    """Tell whoever the job's rules name that this run is final. ``run`` is ``complete_run``'s row.

    The run is already recorded, so trouble while telling is logged and never undoes it.
    """
    told = {"notified": False, "woke_captain": False}
    try:
        await _tell(runtime, run, override, told)
    except Exception:
        logger.exception("announcing cron run %s failed", run["id"])
    return told


async def _tell(runtime, run: dict, override: bool | None, told: dict) -> None:
    db = runtime.db
    job = get_job(db, run["job_id"])
    if job is None:
        return
    await runtime.broadcast_all(ConversationsChangedEvent())
    prune_old_runs(db, job["id"])
    status, previous = run["status"], run["previous_status"]
    summary = _plain(run["summary"] or run["error_reason"] or "no summary", SUMMARY_CHARS)
    retry = " · retrying shortly" if run["retry_after"] else ""
    await post_system_notice(
        runtime, job["subline_conv_id"],
        f"──── cron run finished: {status} · {_duration(run) or 0} s{retry} ────\n{summary}")
    # A failure that will be retried is not news yet, and a person who stopped a run knows it.
    if retry or status not in SEVERITY:
        return
    if not run["dry_run"] and should_notify(job["notify_on"], status, previous, override):
        told["notified"] = await _notify(db, job, run)
        record_notified(db, run["id"], told["notified"])
    if should_wake(job["wake_captain"], status, previous):
        told["woke_captain"] = await _wake(runtime, job, run, told["notified"])


async def stop_worker(runtime, attachment_id: str | None, source: str) -> None:
    """Stop a run's process. A run's process is never resumed, so its temp folder goes too."""
    from .line_process_routes import close_attachment
    att = runtime.db.get_attachment(attachment_id) if attachment_id else None
    if att is None or att["status"] not in LIVE:
        return
    try:
        lock = runtime.resume_locks.setdefault(att["id"], asyncio.Lock())
        async with asyncio.timeout(STOP_WAIT_SECONDS):
            async with lock:
                pass  # a start that is still in progress finishes or is cancelled first
        await close_attachment(runtime, att["id"], source=source)
    except Exception:
        logger.exception("stopping cron worker %s failed", att["id"])


async def finish_run(runtime, run_id: str, status: str, *, summary: str | None = None,
                     error_reason: str | None = None, now: float | None = None,
                     source: str = "cron.finish") -> dict | None:
    """End a run nobody reported on. None when something else ended it first."""
    run = complete_run(runtime.db, run_id, status, summary=summary, error_reason=error_reason, now=now)
    if run is None:
        return None
    await stop_worker(runtime, run["attachment_id"], source)
    await settle(runtime, run)
    return get_run(runtime.db, run_id) or run


def _report_path(db, job_id: str, reported: str | None) -> str | None:
    """The absolute path of a reported file, refused when it is not one of this job's reports."""
    if not reported:
        return None
    base = os.path.realpath(cron_subline.reports_dir(db, job_id))
    target = os.path.realpath(os.path.join(base, reported))
    if not target.startswith(base + os.sep) or not os.path.isfile(target):
        raise ValueError(f"report_path must name a file you wrote under {base}")
    return target


async def handle_cron_report(runtime, attachment_id: str | None, body: CronReportIn) -> dict:
    """Record the report of the run this process was started for. The caller stops the process."""
    db = runtime.db
    run = next(iter(active_runs(db, "attachment_id", attachment_id)), None) if attachment_id else None
    if run is None:
        raise LookupError("this process has no active cron run: it already ended or was never one")
    final = complete_run(
        db, run["id"], body.status, summary=body.summary,
        report_path=_report_path(db, run["job_id"], body.report_path),
        data=body.data, findings=body.findings, state=body.state)
    if final is None:
        raise LookupError("this cron run already ended")
    told = await settle(runtime, final, override=body.notify)
    return {"run": get_run(db, run["id"]) or final, **told}
