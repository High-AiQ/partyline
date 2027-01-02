"""What a cron run is told when it starts: its job, this run's facts and how to finish."""

from __future__ import annotations

from datetime import datetime
import json
from zoneinfo import ZoneInfo

from .line_notes import read_notes

TRIGGERS = {"schedule": "scheduled", "manual": "started by hand", "retry": "retry"}
FINISH = """\
## Finish with one report

Call the `cron_report` tool exactly once, when the work is done and before you end your turn:
`cron_report(status, summary, ...)`. Without it this run is recorded as failed.

- `status`: `success`, `warning` (people should look) or `fail` (the job could not do its work).
- `summary`: what you found, in plain words. It is the text people and the captain read first.
- `report_path`: a Markdown file you wrote under the reports folder, when there is more to say.
- `data`: small JSON numbers or facts worth comparing between runs.
- `findings`: a list of `{id, severity: info|warning|error, title}`; keep an id stable between runs.
- `state`: a small JSON cursor the next run receives as `last_state`. Omit it to keep the current one.
- `notify`: true or false only to overrule the job's own notification rule.

If the tool is missing, POST the same JSON to
`$PARTYLINE_API/api/conversations/$PARTYLINE_CONV_ID/cron-report`.
Your process is stopped as soon as the report is in.

You work alone: nobody answers questions during a run, so decide from what you have and say what
you could not check. The reports folder is the only place in the protected set you may write; the
checkout and its Git directory are read-only, and no write-set request can change that."""


def stamp(value: float | None, timezone: str) -> str:
    if value is None:
        return "never"
    return datetime.fromtimestamp(value, ZoneInfo(timezone)).isoformat(timespec="seconds")


def render(db, job: dict, run: dict, reports_dir: str) -> str:
    """The run's own briefing. Earlier messages on the line are never replayed into it."""
    zone = job["timezone"]
    facts = [
        ("job_name", job["name"]),
        ("run_id", run["id"]),
        ("scheduled_at", stamp(run["scheduled_at"], zone)),
        ("trigger", f"{TRIGGERS.get(run['trigger'], run['trigger'])}, attempt {run['attempt']}"),
        ("dry_run", "true — report as usual, but change nothing outside the reports folder; "
                    "no push notification is sent" if run["dry_run"] else "false"),
        ("time_limit", f"{job['timeout_seconds']} seconds"),
        ("reports_dir", reports_dir),
        ("last_success_at", stamp(job["last_success_at"], zone)),
        ("last_run_status", job["last_run_status"] or "none"),
        ("last_report_path", job["last_report_path"] or "none"),
        ("last_state", json.dumps(job["state"], ensure_ascii=False, sort_keys=True)),
    ]
    parts = [
        f"# Scheduled run of «{job['name']}»\n\nYou were started with fresh context for this one run. "
        "Start the work now; do not wait for a message.",
        "## This run\n\n" + "\n".join(f"- {key}: {value}" for key, value in facts),
        "## Instructions\n\n" + job["instructions"].strip(),
    ]
    if job["include_parent_notes"]:
        for scope, title in (("line", "Notes of the parent line"), ("tree", "Notes of the whole tree")):
            if notes := read_notes(db, job["parent_conv_id"], scope)["notes"].strip():
                parts.append(f"## {title}\n\n{notes}")
    return "\n\n".join([*parts, FINISH])


def started(job: dict, run: dict) -> str:
    """The divider that opens a run on its line."""
    extras = [TRIGGERS.get(run["trigger"], run["trigger"]), stamp(run["scheduled_at"], job["timezone"])]
    if run["attempt"] > 1:
        extras.append(f"attempt {run['attempt']}")
    if run["dry_run"]:
        extras.append("dry run")
    return f"──── cron run started · {' · '.join(extras)} · run {run['id'][:8]} ────"
