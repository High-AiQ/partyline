"""Scheduled jobs: a run's one report, and the captain operations that manage its line's jobs."""

from urllib.parse import quote, urlencode

from ..cron_contracts import CronJobIn, CronJobPatch, CronReportIn
from .client import ApiError
from .validation import validate_arguments

REPORT = "cron_report"
OPERATIONS = ("cron_list", "cron_create", "cron_update", "cron_toggle", "cron_run_now", "cron_runs",
              "cron_get_report")

_NOTES = {
    "name": "Unique on your line; also names the job's own line.",
    "schedule": "Five-field cron expression or a macro such as @daily.",
    "timezone": "IANA name, for example Europe/Berlin. Default: the server's own.",
    "preset": "Name of the process preset each run starts.",
    "cwd": "Folder a run reads from, inside your line's own folder. Default: your line's folder.",
    "instructions": "Required format: Markdown. What each run must check, and what counts as success, "
                    "warning and fail. A run sees nothing else of this chat.",
    "enabled": "False creates or leaves the job paused.",
    "include_global_prose": "Give runs the instance's global guidance.",
    "include_parent_notes": "Give runs your line's notes and the tree's notes.",
    "desktop_enabled": "Let runs request desktop control.",
    "wake_captain": "When a finished run wakes you.",
    "notify_on": "When a finished run sends people a push notification.",
    "timeout_seconds": "A run is stopped after this long; it is warned at 80%.",
    "max_retries": "Retries after a timeout or interruption. A reported fail is never retried.",
    "overlap_policy": "A start is skipped while the previous run is still active.",
}
_REPORT_NOTES = {
    "status": "success, warning (people should look) or fail (the job could not do its work).",
    "summary": "What you found, in plain words; people read this first.",
    "report_path": "A file you wrote under this run's reports folder.",
    "data": "Small JSON facts worth comparing between runs; 8 KB at most.",
    "findings": "Problems found; keep each id stable between runs.",
    "state": "Small JSON cursor handed to the next run; omit to keep the current one. 8 KB at most.",
    "notify": "Overrule the job's notification rule for this run.",
}


def _described(model, notes: dict, drop: tuple = ()) -> dict:
    schema = model.model_json_schema()
    for name in drop:
        schema["properties"].pop(name)
    for name, field in schema["properties"].items():
        field["description"] = notes[name]
    return schema


def _object(properties: dict, required: list) -> dict:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


_JOB = {"type": "string", "minLength": 1, "description": "Job id from cron_list."}
_RUN = {"type": "string", "minLength": 1, "description": "Run id from cron_runs."}


def _update_schema() -> dict:
    schema = _described(CronJobPatch, _NOTES, ("command",))
    return {**schema, "properties": {"job_id": _JOB, **schema["properties"]}, "required": ["job_id"]}


_TOOLS = {
    "cron_list": ("List your line's scheduled jobs with their next start and last result, and the changes "
                  "still waiting for a person.", _object({}, [])),
    "cron_create": ("Propose a scheduled job on your line. instructions must be Markdown. A person approves "
                    "it before it exists; each run is a fresh process that can only read the folder and "
                    "writes to its own reports folder.", _described(CronJobIn, _NOTES, ("command",))),
    "cron_update": ("Propose a change to a job; pass only what changes. instructions must be Markdown and "
                    "replaces the whole text. A person approves the diff.", _update_schema()),
    "cron_toggle": ("Enable or pause a job at once.", _object(
        {"job_id": _JOB, "enabled": {"type": "boolean"}}, ["job_id", "enabled"])),
    "cron_run_now": ("Start a run of a job now. dry_run sends no push notification and leaves the job's "
                     "history and state alone. Skipped while a run is active.", _object(
                         {"job_id": _JOB, "dry_run": {"type": "boolean"}}, ["job_id"])),
    "cron_runs": ("List a job's runs, newest first.", _object(
        {"job_id": _JOB, "limit": {"type": "integer", "minimum": 1, "maximum": 100,
                                   "description": "Default 25."}}, ["job_id"])),
    "cron_get_report": ("Read one run with the text of its report file (32 KB at most).", _object(
        {"job_id": _JOB, "run_id": _RUN}, ["job_id", "run_id"])),
}
_REPORT_TOOL = {"name": REPORT, "description": (
    "END this scheduled run: report its result exactly once. Your process is stopped afterwards. "
    "A run that ends without it is recorded as failed."),
    "inputSchema": _described(CronReportIn, _REPORT_NOTES)}


def tool_list(state):
    actions = state.get("actions", [])
    tools = [_REPORT_TOOL] if REPORT in actions else []
    if "cron_manage" in actions:
        tools += [{"name": name, "description": text, "inputSchema": schema}
                  for name, (text, schema) in _TOOLS.items()]
    return tools


def call(client, name, args, state):
    tool = next((item for item in tool_list(state) if item["name"] == name), None)
    if tool is None:
        raise ApiError(f"{name} is for the process of a scheduled run, on its own line" if name == REPORT
                       else f"{name} is for the captain of a line, on its own line")
    validate_arguments(tool["inputSchema"], args)
    line = f"/api/conversations/{quote(client.home, safe='')}"
    body = dict(args)
    if name == REPORT:
        return client.request("POST", f"{line}/cron-report", body)
    base = f"{line}/crons"
    if name == "cron_list":
        return client.request("GET", base)
    if name == "cron_create":
        return client.request("POST", base, body)
    job = f"{base}/{quote(body.pop('job_id'), safe='')}"
    if name == "cron_update":
        return client.request("PUT", job, body)
    if name == "cron_toggle":
        return client.request("POST", f"{job}/toggle", body)
    if name == "cron_run_now":
        return client.request("POST", f"{job}/run", {"dry_run": False, **body})
    if name == "cron_runs":
        return client.request("GET", f"{job}/runs?{urlencode({'limit': body.get('limit', 25)})}")
    return client.request("GET", f"{job}/runs/{quote(body['run_id'], safe='')}")
