"""What a machine token may do on a cron subline, and which lines are cron sublines.

A cron subline belongs to its scheduled job, not to the captain above it. The captain reads
it and manages the job from its own line; the process the scheduler starts there reads and
writes its own line and files its one report. The rule is an allowlist keyed on the line, so
it holds even for a process that somehow carries the captain flag there. People are never
limited here.
"""

from __future__ import annotations

from collections.abc import Iterable

from fastapi import HTTPException

from .hierarchy import ancestors, child_ids, descendants

WORKER = frozenset({"read", "write", "cron_report"})


def cron_job_id(db, conv_id: str | None) -> str | None:
    """The job a line belongs to, or None when it is an ordinary line."""
    if not conv_id or not hasattr(db, "_exec"):
        return None  # a stand-in database has no cron sublines
    row = db._exec("SELECT cron_job_id FROM conversations WHERE id=?", (conv_id,)).fetchone()
    return row["cron_job_id"] if row else None


def is_cron_subline(db, conv_id: str | None) -> bool:
    return bool(cron_job_id(db, conv_id))


def cron_lines(db) -> set[str]:
    if not hasattr(db, "_exec"):
        return set()
    return {row["id"] for row in db._exec(
        "SELECT id FROM conversations WHERE cron_job_id IS NOT NULL").fetchall()}


def without_cron(db, line_ids: Iterable[str]) -> list[str]:
    """The lines that carry a captain's work: scheduled sublines are not child work."""
    hidden = cron_lines(db)
    return [line_id for line_id in line_ids if line_id not in hidden]


def work_child_ids(db, conv_id: str, *, include_archived: bool = True) -> list[str]:
    return without_cron(db, child_ids(db, conv_id, include_archived=include_archived))


def mentionable_below(db, conv_id: str) -> set[str]:
    """Lines under this one whose processes a mention may ring: never a scheduled run."""
    return set(without_cron(db, descendants(db, conv_id)))


def mentionable_above(db, conv_id: str) -> set[str]:
    """Lines over this one a mention may ring: none from a run, whose job decides who is woken."""
    return set() if is_cron_subline(db, conv_id) else set(ancestors(db, conv_id))


def machine_decision(db, principal, conv: dict, capability: str) -> bool | None:
    """The answer for a cron subline or a cron capability, or None for every other question."""
    home, target = principal.conv_id, conv["id"]
    if conv.get("cron_job_id"):
        if home == target:
            return capability in WORKER
        return (capability == "read" and bool(principal.is_lead)
                and target in descendants(db, home))
    if capability == "cron_report" or is_cron_subline(db, home):
        return False
    if capability == "cron_manage":
        from .orchestrator_store import task
        return bool(principal.is_lead) and home == target and not task(db, target)
    return None


def desktop_blocked(db, conv_id: str | None) -> bool:
    """Whether this line is a cron subline whose job was not given the desktop."""
    job_id = cron_job_id(db, conv_id)
    if not job_id:
        return False
    row = db._exec("SELECT desktop_enabled FROM cron_jobs WHERE id=?", (job_id,)).fetchone()
    return not (row and row["desktop_enabled"])


def deny_desktop(db, conv_id: str) -> None:
    if desktop_blocked(db, conv_id):
        raise HTTPException(
            403, "this cron job has no desktop access; a person can enable it on the job")


def deny_cron_line(db, conv_id: str, action: str) -> None:
    """Refuse an operation that would turn a cron subline into an ordinary line."""
    if is_cron_subline(db, conv_id):
        raise HTTPException(409, f"a cron subline cannot {action}; manage it through its job")


def deny_relink(db, conv_id: str, parent_id: str | None) -> None:
    deny_cron_line(db, conv_id, "move to another parent")
    deny_cron_line(db, parent_id, "have child lines")
