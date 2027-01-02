"""Wake at the next cron deadline or database change, start what is due, watch what runs.

Like ``heartbeat_scheduler`` this never looks at the clock on a schedule of its own. Each pass
reads the rows, starts or ends what they call for, and returns the one moment it must look
again: a job's next start, a retry, a run's 80 % nudge, its time limit, or the end of the
short grace a finished turn gets for its last words. Anything else that matters is a database
change, and that wakes the loop.

A pass only decides. The slow work (starting a process, stopping one, sending a push) runs in
one task per run, so a start stuck on a dialog delays no other job.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time

from .cron_finish import finish_run, settle
from .cron_run_queue import active_runs
from .cron_runner import failure, start as start_run
from .cron_store import claim_due_jobs, get_job, next_wakeup_at, reconcile_interrupted_runs
from .mention_relay import LIVE, post_private

logger = logging.getLogger(__name__)
NUDGE_AT = 0.8
NUDGE = "~20% time remaining — wrap up and call cron_report now with partial findings"
# A transcript can post a turn's last words just after the turn ends; the summary quotes them.
REPORT_GRACE_SECONDS = 5.0
SNIPPET_CHARS = 700
RETRY_PASS_SECONDS = 60.0  # after a pass that failed: a schedule must not wait for a lucky event
RESTARTED = "Partyline restarted while this run was active"


def turn_over(runtime, attachment_id: str) -> bool:
    """Whether this process had a turn and has none now. A CLI without turn receipts never says so."""
    presence = getattr(runtime, "presence", None)
    return bool(
        presence is not None and presence.completion(attachment_id) == "receipt"
        and presence.counts.get(attachment_id) and not presence.is_working(attachment_id)
        and not presence.queue.held_count(attachment_id))


def last_words(db, run: dict, att: dict | None) -> str:
    row = db._exec(
        "SELECT body FROM messages WHERE conv_id=? AND sender_type='agent' AND sender=? AND created_at>=? "
        "ORDER BY id DESC LIMIT 1",
        (run["subline_conv_id"], att["name"] if att else "", run["started_at"] or 0)).fetchone()
    said = str(row["body"]).strip()[:SNIPPET_CHARS] if row else ""
    return f"No cron_report. Last message: {said}" if said else "No cron_report, and nothing was said."


class CronScheduler:
    def __init__(self, runtime, *, clock=time.time, changed=lambda: None):
        self.runtime, self.clock, self.changed = runtime, clock, changed
        self.tasks: dict[str, asyncio.Task] = {}
        self.launching: set[str] = set()
        self.nudged: set[str] = set()
        self.quiet_since: dict[str, float] = {}
        # Tasks run outside the loop's own "ignore my writes" context: what they change is news.
        self.context = contextvars.copy_context()

    def _begin(self, run_id: str, work, *, launching: bool = False) -> None:
        """One task per run at a time; its end wakes the loop, which skipped the run meanwhile."""
        task = asyncio.create_task(self._guard(run_id, work), context=self.context.copy())
        self.tasks[run_id] = task
        if launching:
            self.launching.add(run_id)

        def done(finished):
            if self.tasks.get(run_id) is finished:
                del self.tasks[run_id]
                self.launching.discard(run_id)
            self.changed()

        task.add_done_callback(done)

    async def _guard(self, run_id: str, work) -> None:
        try:
            await work
        except Exception:
            logger.exception("cron run %s: step failed", run_id)

    async def _launch(self, run: dict) -> None:
        """A start that fails ends the run instead of leaving it queued."""
        try:
            await start_run(self.runtime, run, clock=self.clock)
        except Exception as exc:
            logger.warning("cron run %s could not start", run["id"], exc_info=True)
            # From here the run is being closed: ending it must not read as "stopped while starting".
            self.launching.discard(run["id"])
            await finish_run(self.runtime, run["id"], now=self.clock(), source="cron.start_failed",
                             **failure(exc))

    def start(self) -> None:
        """Close what a previous server left open, before anything new is claimed."""
        for run in reconcile_interrupted_runs(self.runtime.db, self.clock()):
            self._begin(run["id"], settle(self.runtime, {**run, "summary": run["summary"] or RESTARTED}))

    async def stop(self) -> None:
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def tick(self) -> float | None:
        """One pass over the rows; seconds until the next deadline, or None for no deadline."""
        db, now = self.runtime.db, self.clock()
        claim_due_jobs(db, now)
        runs = active_runs(db)
        current = {run["id"] for run in runs}
        for run_id in self.launching - current:
            self.tasks[run_id].cancel()  # stopped or deleted while its process was starting
        self.launching &= current
        self.nudged &= current
        self.quiet_since = {key: at for key, at in self.quiet_since.items() if key in current}
        deadlines = [next_wakeup_at(db)]
        for run in runs:
            if run["status"] == "running":
                deadlines.append(self._watch(run, now))
            elif run["id"] not in self.tasks:
                self._begin(run["id"], self._launch(run), launching=True)
        due = [at for at in deadlines if at is not None]
        return max(0.0, min(due) - now) if due else None

    def _watch(self, run: dict, now: float) -> float | None:
        db, run_id = self.runtime.db, run["id"]
        job = get_job(db, run["job_id"])
        limit = job["timeout_seconds"] if job else 0
        ends = (run["started_at"] or now) + limit
        if now >= ends:
            # Whatever this run's task still does (a start, a nudge), the limit ends it.
            if task := self.tasks.pop(run_id, None):
                task.cancel()
            self.launching.discard(run_id)
            self._begin(run_id, finish_run(
                self.runtime, run_id, "timed_out", summary=f"The run passed its {limit} second limit.",
                error_reason="timeout", now=now, source="cron.timeout"))
            return None
        if run_id in self.tasks:
            return ends
        att = db.get_attachment(run["attachment_id"]) if run["attachment_id"] else None
        if att is None or att["status"] not in LIVE or turn_over(self.runtime, att["id"]):
            waits = self.quiet_since.setdefault(run_id, now) + REPORT_GRACE_SECONDS
            if now < waits:
                return min(waits, ends)
            self._begin(run_id, finish_run(
                self.runtime, run_id, "fail", summary=last_words(db, run, att),
                error_reason="missing_cron_report", now=now, source="cron.missing_report"))
            return None
        self.quiet_since.pop(run_id, None)
        nudge_at = ends - limit * (1 - NUDGE_AT)
        if run_id in self.nudged:
            return ends
        if now < nudge_at:
            return nudge_at
        self.nudged.add(run_id)
        self._begin(run_id, post_private(
            self.runtime, run["subline_conv_id"], "system", "system", f"@{att['name']} {NUDGE}",
            audience=att["id"], private=True, route_first=True))
        return ends


async def run(runtime, *, clock=time.time) -> None:
    """Run cron jobs until the server stops; runs still active then are settled at the next start."""
    with runtime.db.events.subscribe("cron_jobs", "cron_runs", "attachments", "conversations") as events:
        scheduler = CronScheduler(runtime, clock=clock, changed=events.changes.notify)
        try:
            scheduler.start()
            while True:
                delay = RETRY_PASS_SECONDS
                with events.processing():
                    try:
                        delay = scheduler.tick()
                    except Exception:
                        logger.exception("cron scheduler pass failed; trying again shortly")
                await events.wait(delay)
        finally:
            await scheduler.stop()
