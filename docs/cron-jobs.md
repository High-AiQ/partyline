# Cron jobs

A line with an appointed captain can own scheduled jobs. Each job has Markdown instructions, a
preset and a schedule. Every run is a new process with fresh context; it does the work, calls
`cron_report` once and is stopped.

A job has its own permanent child line. Its runs, messages and reports collect there.

| DO | DO NOT |
| --- | --- |
| Write `instructions` in Markdown, complete on their own: what to check, where, and what counts as `success`, `warning` and `fail` | Assume a run knows the chat; it sees only its briefing |
| Keep facts for the next run in `state` | Expect a run to remember the last one |
| Write longer results to a file in the run's `reports_dir` and name it in `report_path` | Ask a run to edit or commit code; its checkout is read-only |

## Who may do what

| Action | Person | Captain, on its own line |
| --- | --- | --- |
| Create or update a job | at once | files an approval with a diff; a person decides |
| Custom `command`, or a `cwd` outside the line's folder | yes | no |
| Pause or enable, run now, read runs and reports | yes | yes |
| Stop a run, delete a job, import a file | yes | no |

On the job's line a captain can only read: it cannot post, attach, close, archive or relink, and
@mentions do not cross that line in either direction. Sub-captains manage the jobs of their own
line; task lines have none.

An approval is checked again when a person approves it. If the job changed in the meantime the diff
is refreshed and the approval has to be confirmed once more.

## A job's settings

| Field | Default | Meaning |
| --- | --- | --- |
| `name` | required | unique on the line |
| `schedule`, `timezone` | required, the server's zone | five-field cron expression or a macro such as `@daily` |
| `preset` | required | the process preset each run starts |
| `instructions` | required | Markdown |
| `cwd` | the line's folder | where a run works |
| `include_global_prose`, `include_parent_notes` | `true` | add the instance's guidance; add the line and tree notes |
| `desktop_enabled` | `false` | let runs use the `desktop_*` tools |
| `wake_captain` | `always` | `always`, `on_warning_or_fail`, `on_change`, `never` |
| `notify_on` | `all` | `all`, `warnings_and_errors`, `errors_only`, `on_change`, `never`; sent as a [push notification](push-notifications.md) |
| `timeout_seconds` | `600` | 60 to 3600 |
| `max_retries` | `1` | 0 to 3, for timeouts and interruptions only |

## A run

Runs start on schedule whether or not the captain is running. A start is skipped while the job's
previous run is still active. The process is told its run id, times, the last result and report,
the last `state`, and its `reports_dir`.

`cron_report` takes `status` (`success`, `warning`, `fail`) and `summary`, and optionally
`report_path`, `data`, `findings`, `state` and `notify`. `report_path` must be a file inside the
reports folder; the API returns at most 32 KB of it.

| How a run ends | Status | Retried |
| --- | --- | --- |
| `cron_report` | as reported | no |
| Turn finished or process exited without a report | `fail`, `missing_cron_report` | no |
| Preset or folder is gone | `fail`, `misconfigured` | no |
| Time limit; a private reminder is sent at 80 % | `timed_out` | after 60 s |
| The process could not start, or Partyline restarted | `interrupted` | after 60 s |
| Stopped by a person | `cancelled` | no; nobody is notified |

Nobody is notified of a failure that is about to be retried. The next run is compared with the last
status people were told, and a dry run postpones a due retry. When another run is active
as a retry comes due, that run takes its place and its attempt number. A process whose adapter does
not prove its turns ends by report, exit or time limit.

A **dry run** (`dry_run: true`) works like any other, and its result still wakes the captain as
configured. It sends no push notification and leaves the job's history and `state` unchanged.

The captain receives the result as a message on its line. If it is not running, the message waits
for it.

## What a run may write

The [write fence](write-fence.md) makes a run's checkout, its repository and Git directory, and the
other jobs' reports read-only, even where the line itself may write. The job's own reports folder
is its only writable place in the protected set. A write-set request cannot widen this. As for every
fenced process, paths outside the protected set are not covered.

Reports live in `<PARTYLINE_DB stem>/cron-reports/<job id>/`, or under `PARTYLINE_CRON_REPORTS_DIR`.
They are deleted when the job's line is permanently deleted.

## Archiving

Archiving a line also archives its jobs' lines and pauses the jobs. An active run blocks that unless
`stop_processes=true`. After restoring the line, enable a job to bring its line back.

## Tools

| Tool | For | Use |
| --- | --- | --- |
| `cron_report` | a run's process | the one report; listed directly |
| `cron_list` | captain | jobs, next starts, pending approvals |
| `cron_create`, `cron_update` | captain | propose; `instructions` must be Markdown |
| `cron_toggle` | captain | pause or enable |
| `cron_run_now` | captain | start a run, optionally `dry_run` |
| `cron_runs`, `cron_get_report` | captain | runs of a job; one run with its report text |

Captain operations run through `captain(op, args)`:

```text
captain(op="cron_create", args={"name": "Nightly check", "schedule": "0 3 * * *",
  "preset": "checker", "instructions": "# Nightly check\n\n1. Read `config/`.\n2. ..."})
```

Routes are listed in the [API inventory](mcp/api-inventory.md#cron-jobs-addendum).
