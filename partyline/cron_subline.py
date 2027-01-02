"""The persistent line behind one cron job, its reports folder, and what a run there may touch.

Every job owns one child line of its parent, so all of its runs, messages and reports stay in
one place. The line records no working directory of its own: a run works in the folder the
job names, or the parent line's, and that folder is read-only to it. What a run may write is
its reports folder, which lives beside the database and outside any repository.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import uuid

from .cron_scope import cron_job_id
from .cron_store import get_job
from .hierarchy import create_child_conversation
from .line_worktree import repo_root, rev

REPORTS_DIR_ENV = "PARTYLINE_CRON_REPORTS_DIR"
MAX_REPORT_BYTES = 32 * 1024


def reports_root(db) -> Path:
    """``~/.partyline.db`` gives ``~/.partyline/cron-reports``, like uploads and snapshots."""
    override = (os.environ.get(REPORTS_DIR_ENV) or "").strip()
    if override:
        return Path(os.path.abspath(os.path.expanduser(override)))
    return Path(os.path.splitext(os.path.abspath(os.path.expanduser(str(db.path))))[0]) / "cron-reports"


def reports_dir(db, job_id: str, *, create: bool = False) -> Path:
    if not job_id or Path(job_id).name != job_id or job_id in (".", ".."):
        raise ValueError("not a cron job id")
    path = reports_root(db) / job_id
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def remove_reports(db, job_id: str | None) -> None:
    """Delete one job's reports; the folder belongs to the job and to nothing else."""
    if not job_id:
        return
    path = reports_dir(db, job_id)
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)


def _line_name(db, parent_conv_id: str, name: str) -> str:
    """The job's name, numbered when a sibling line already carries it."""
    taken = {row["name"].lower() for row in db._exec(
        "SELECT name FROM conversations WHERE parent_id=? AND archived_at IS NULL",
        (parent_conv_id,)).fetchall()}
    candidate, number = name, 2
    while candidate.lower() in taken:
        candidate, number = f"{name} ({number})", number + 1
    return candidate


def create_subline(db, parent_conv_id: str, job_id: str, name: str) -> dict:
    """The job's own child line, marked so every rule about cron sublines applies from birth.

    The folder comes first: it is the step a full or read-only disk refuses, before any row exists.
    """
    reports_dir(db, job_id, create=True)
    line = create_child_conversation(
        db, parent_conv_id, str(uuid.uuid4()), _line_name(db, parent_conv_id, name))
    db._exec("UPDATE conversations SET cron_job_id=? WHERE id=?", (job_id, line["id"]))
    return db.get_conversation(line["id"])


def rename_subline(db, job: dict, previous: str) -> None:
    """A renamed job renames its line, unless a person had given the line another name."""
    line = db.get_conversation(job["subline_conv_id"])
    if line and line["name"] == previous and previous != job["name"]:
        db._exec("UPDATE conversations SET name=? WHERE id=?",
                 (_line_name(db, job["parent_conv_id"], job["name"]), line["id"]))


def wire(db, att: dict) -> None:
    """Narrow an attachment that starts on a cron subline to what its job allows."""
    job_id = cron_job_id(db, att.get("conv_id"))
    if not job_id:
        return
    att["cron_reports_dir"] = str(reports_dir(db, job_id, create=True))
    att["write_grants"] = []  # a run writes its reports folder and nothing else that is protected
    att["protected_roots"] = sorted({*(att.get("protected_roots") or []), *_read_only_roots(att)})
    job = get_job(db, job_id)
    if job is not None and not job["include_global_prose"]:
        att["global_prose"] = None
        att["global_prose_excluded"] = True


def _read_only_roots(att: dict) -> set[str]:
    """The run's own folder, the checkout around it and its repository, even one no line has used.

    A linked worktree may lie outside the main checkout, so both roots are named.
    The folder is skipped when it holds the home directory: a command-line agent keeps its own
    sessions and credentials there and could not start.
    """
    cwd = os.path.realpath(att.get("cwd") or "") if att.get("cwd") else ""
    home = os.path.realpath(os.path.expanduser("~"))
    roots = {os.path.dirname(att["cron_reports_dir"])}  # the other jobs' reports
    checkout = rev(cwd, "rev-parse", "--path-format=absolute", "--show-toplevel") if cwd else None
    for path in (cwd, *(os.path.realpath(root) for root in (checkout, repo_root(cwd)) if root)):
        if path and os.path.isdir(path) and not (home + os.sep).startswith(path.rstrip(os.sep) + os.sep):
            roots.add(path)
    return roots


def read_report(db, job_id: str, recorded: str | None) -> str | None:
    """The text a run reported, only when it is a plain file inside the job's own folder.

    The process chose the path and owns the folder, so the path is resolved first: a symlink to
    the database or to a key outside the folder reads as no report.
    """
    if not recorded:
        return None
    base = os.path.realpath(reports_dir(db, job_id))
    target = os.path.realpath(os.path.join(base, recorded))
    if not target.startswith(base + os.sep):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(target, flags)
    except OSError:
        return None
    with os.fdopen(descriptor, "rb") as source:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return None
        raw = source.read(MAX_REPORT_BYTES + 1)
    text = raw[:MAX_REPORT_BYTES].decode("utf-8", errors="replace")
    return text + "\n\n[truncated at 32 KB]" if len(raw) > MAX_REPORT_BYTES else text
