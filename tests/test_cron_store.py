"""Unit tests for cron schema migrations, transactional store, diffs, and policies."""

from pathlib import Path
import sqlite3
import tempfile
import unittest

from partyline.cron_contracts import CronFinding, CronJobPatch
from partyline.cron_schema import CRON_MIGRATIONS
from partyline.cron_store import (
    build_approval_diff, claim_due_jobs, complete_run, create_approval, create_job,
    delete_approval, delete_job, get_approval, get_job, get_job_by_subline,
    list_approvals, list_jobs, mark_run_started, next_wakeup_at, prune_old_runs,
    reconcile_interrupted_runs, should_notify, should_wake, toggle_job, update_job,
)
from partyline.db import Db


def _apply_cron_migrations(db: Db) -> None:
    with db.lock:
        for mig in CRON_MIGRATIONS:
            try:
                db.conn.execute(mig)
            except (sqlite3.OperationalError, sqlite3.IntegrityError):
                pass
        db.conn.commit()


def _job_input(**overrides):
    return {
        "name": "nightly-audit", "schedule": "0 * * * *", "timezone": "UTC",
        "preset": "worker", "instructions": "# Audit\nCheck status.\n", **overrides,
    }


class CronStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Db(Path(self._tmp.name) / "test.db")
        self.addCleanup(self.db.close)
        _apply_cron_migrations(self.db)

    def test_migrations_idempotent(self):
        _apply_cron_migrations(self.db)
        cols = {r["name"] for r in self.db._exec("PRAGMA table_info(conversations)").fetchall()}
        self.assertIn("cron_job_id", cols)
        tables = {
            r["name"] for r in self.db._exec("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        self.assertTrue({"cron_jobs", "cron_runs", "cron_approvals"}.issubset(tables))

    def test_job_crud_uniqueness_and_same_schedule_preserves_due(self):
        now = 1_700_000_000.0
        job = create_job(self.db, parent_conv_id="p1", subline_conv_id="s1",
                         created_by="human", data=_job_input(), now=now)
        self.assertTrue(job["enabled"] and job["approved"])
        self.assertGreater(job["next_run_at"], now)
        self.assertEqual(get_job(self.db, job["id"])["name"], "nightly-audit")
        self.assertEqual(get_job_by_subline(self.db, "s1")["id"], job["id"])
        self.assertEqual(len(list_jobs(self.db, "p1")), 1)
        self.assertEqual(list_jobs(self.db, "other"), [])
        with self.assertRaises(sqlite3.IntegrityError):
            create_job(self.db, parent_conv_id="p1", subline_conv_id="s2",
                       created_by="human", data=_job_input(), now=now)
        unapproved = create_job(self.db, parent_conv_id="p1", subline_conv_id="s3",
                                created_by="agent", data=_job_input(name="pending"),
                                approved=False, now=now)
        self.assertIsNone(unapproved["next_run_at"])

        # Saving identical schedule/timezone/enabled after deadline preserves due next_run_at.
        due_at = job["next_run_at"]
        same = update_job(self.db, job["id"],
                          CronJobPatch(schedule="0 * * * *", timezone="UTC", enabled=True,
                                       instructions="Updated body"),
                          now=due_at + 120)
        self.assertEqual(same["next_run_at"], due_at)
        rescheduled = update_job(self.db, job["id"], {"schedule": "*/15 * * * *"}, now=now + 10)
        self.assertNotEqual(rescheduled["next_run_at"], due_at)
        self.assertIsNone(update_job(self.db, "missing", {"name": "x"}))

        paused = toggle_job(self.db, job["id"], False, now=now + 20)
        self.assertFalse(paused["enabled"])
        self.assertIsNone(paused["next_run_at"])
        resumed = toggle_job(self.db, job["id"], True, now=now + 30)
        self.assertTrue(resumed["enabled"])
        self.assertGreater(resumed["next_run_at"], now + 30)
        self.assertTrue(delete_job(self.db, job["id"]))
        self.assertIsNone(get_job(self.db, job["id"]))
        self.assertFalse(delete_job(self.db, job["id"]))

    def test_approvals_and_diff_builder(self):
        create_diff = build_approval_diff(None, _job_input(enabled=True))
        self.assertIn("+ name: 'nightly-audit'", create_diff)
        self.assertIn("+++ proposed/instructions.md", create_diff)
        existing = _job_input(enabled=True, timeout_seconds=600)
        proposed = {**existing, "enabled": False, "instructions": "# Audit\nUpdated line.\n"}
        update_diff = build_approval_diff(existing, proposed)
        self.assertIn("- enabled: True", update_diff)
        self.assertIn("+ enabled: False", update_diff)
        self.assertIn("-Check status.", update_diff)
        self.assertIn("+Updated line.", update_diff)
        self.assertEqual(build_approval_diff(existing, existing), "")
        app = create_approval(self.db, parent_conv_id="p1", action="update", requester="agent",
                              job_id="j1", existing_job=existing, payload=proposed, now=100.0)
        self.assertIn("+Updated line.", app["diff_text"])
        self.assertFalse(get_approval(self.db, app["id"])["payload"]["enabled"])
        self.assertEqual(len(list_approvals(self.db, "p1")), 1)
        self.assertTrue(delete_approval(self.db, app["id"]))
        self.assertIsNone(get_approval(self.db, app["id"]))
        with self.assertRaises(ValueError):
            create_approval(self.db, parent_conv_id="p1", action="delete", requester="agent", payload={})

    def test_notify_and_wake_policies(self):
        for args, expected in (
            (("all", "success", "success", None), True),
            (("never", "fail", "success", None), False),
            (("never", "success", "success", True), True),
            (("all", "fail", "success", False), False),
            (("warnings_and_errors", "warning", None, None), True),
            (("warnings_and_errors", "success", None, None), False),
            (("errors_only", "warning", None, None), False),
            (("errors_only", "fail", None, None), True),
            (("errors_only", "timed_out", None, None), True),
            (("on_change", "success", None, None), True),
            (("on_change", "success", "success", None), False),
            (("on_change", "fail", "success", None), True),
            (("unknown", "fail", None, None), False),
        ):
            self.assertIs(should_notify(*args), expected, args)
        for args, expected in (
            (("always", "success", "success"), True),
            (("never", "fail", "success"), False),
            (("on_warning_or_fail", "warning", "success"), True),
            (("on_warning_or_fail", "success", "success"), False),
            (("on_change", "success", None), True),
            (("on_change", "success", "success"), False),
            (("on_change", "warning", "success"), True),
            (("unknown", "fail", None), False),
        ):
            self.assertIs(should_wake(*args), expected, args)

    def test_claim_overlap_complete_replay_guard_and_infra_retry(self):
        t0 = 1_700_000_000.0
        job = create_job(self.db, parent_conv_id="p1", subline_conv_id="s1",
                         created_by="human", data=_job_input(max_retries=1), now=t0)
        due_at = job["next_run_at"]
        self.assertEqual(next_wakeup_at(self.db), due_at)
        self.assertEqual(claim_due_jobs(self.db, due_at - 1), [])

        run1 = claim_due_jobs(self.db, due_at)[0]
        self.assertEqual((run1["status"], run1["attempt"]), ("queued", 1))
        next_due = get_job(self.db, job["id"])["next_run_at"]
        self.assertEqual(claim_due_jobs(self.db, next_due), [])
        skipped = self.db._exec(
            "SELECT * FROM cron_runs WHERE job_id=? AND status='skipped_overlap'", (job["id"],)
        ).fetchall()
        self.assertEqual(len(skipped), 1)

        started = mark_run_started(self.db, run1["id"], attachment_id="att1", now=due_at + 1)
        self.assertEqual((started["status"], started["attachment_id"]), ("running", "att1"))
        self.assertIsNone(mark_run_started(self.db, run1["id"]))

        timed_out = complete_run(self.db, run1["id"], "timed_out", error_reason="timeout",
                                 retry_delay_seconds=30.0, now=due_at + 10)
        self.assertEqual(timed_out["retry_after"], due_at + 40.0)
        self.assertTrue(timed_out["status_changed"])
        self.assertEqual(get_job(self.db, job["id"])["consecutive_failures"], 1)
        self.assertEqual(next_wakeup_at(self.db), due_at + 40.0)

        retried = claim_due_jobs(self.db, due_at + 40.0)
        self.assertEqual((len(retried), retried[0]["trigger"], retried[0]["attempt"]), (1, "retry", 2))
        run2 = retried[0]

        # Replaying completion on already-terminal run1 is a no-op (no double failure, no re-armed retry).
        self.assertIsNone(complete_run(self.db, run1["id"], "timed_out", now=due_at + 45))
        self.assertEqual(get_job(self.db, job["id"])["consecutive_failures"], 1)
        self.assertIsNone(
            self.db._exec("SELECT retry_after FROM cron_runs WHERE id=?", (run1["id"],)).fetchone()[0]
        )

        # Exhausted retry budget schedules no further retry.
        timed_out2 = complete_run(self.db, run2["id"], "timed_out", now=due_at + 50)
        self.assertIsNone(timed_out2["retry_after"])
        self.assertTrue(timed_out2["status_changed"])  # the held first failure was never announced

        # Explicit "fail" never auto-retries.
        next_due = get_job(self.db, job["id"])["next_run_at"]
        run3 = claim_due_jobs(self.db, next_due)[0]
        failed = complete_run(self.db, run3["id"], "fail", summary="bad", now=next_due + 5)
        self.assertIsNone(failed["retry_after"])
        self.assertEqual(get_job(self.db, job["id"])["consecutive_failures"], 3)

        # Success resets failures and persists state/report/findings.
        next_due = get_job(self.db, job["id"])["next_run_at"]
        run4 = claim_due_jobs(self.db, next_due)[0]
        done = complete_run(
            self.db, run4["id"], "success", summary="ok", report_path="reports/r4.md",
            data={"ok": True}, findings=[CronFinding(id="f1", severity="info", title="clean")],
            state={"cursor": 42}, notified=True, now=next_due + 5,
        )
        self.assertTrue(done["status_changed"] and done["notified"])
        self.assertEqual(done["findings"][0]["id"], "f1")
        refreshed = get_job(self.db, job["id"])
        self.assertEqual((refreshed["consecutive_failures"], refreshed["last_success_at"]), (0, next_due + 5))
        self.assertEqual(
            (refreshed["last_report_path"], refreshed["state"]),
            ("reports/r4.md", {"cursor": 42}),
        )
        with self.assertRaises(ValueError):
            complete_run(self.db, run4["id"], "running")
        self.assertIsNone(complete_run(self.db, "missing", "success"))

    def test_retry_eligibility_rechecked_on_pause_and_max_retries_drop(self):
        t0 = 1_700_000_000.0
        j1 = create_job(self.db, parent_conv_id="p1", subline_conv_id="s1",
                        created_by="human", data=_job_input(name="j1", max_retries=1), now=t0)
        r1 = claim_due_jobs(self.db, j1["next_run_at"])[0]
        complete_run(self.db, r1["id"], "timed_out", retry_delay_seconds=30, now=j1["next_run_at"] + 5)
        retry_at = j1["next_run_at"] + 35
        self.assertEqual(next_wakeup_at(self.db), retry_at)

        # Pausing hides the retry deadline; another due job claiming must NOT cancel it.
        j2 = create_job(self.db, parent_conv_id="p1", subline_conv_id="s2",
                        created_by="human", data=_job_input(name="j2", schedule="*/5 * * * *"), now=t0)
        toggle_job(self.db, j1["id"], False, now=j1["next_run_at"] + 10)
        self.assertEqual(next_wakeup_at(self.db), j2["next_run_at"])
        self.assertEqual([r["job_id"] for r in claim_due_jobs(self.db, retry_at)], [j2["id"]])
        toggle_job(self.db, j1["id"], True, now=retry_at + 1)
        self.assertEqual(next_wakeup_at(self.db), retry_at)

        # Lowering max_retries to 0 hides deadline and prevents claiming attempt 2.
        update_job(self.db, j1["id"], {"max_retries": 0}, now=retry_at + 2)
        self.assertNotEqual(next_wakeup_at(self.db), retry_at)
        self.assertEqual(claim_due_jobs(self.db, retry_at + 3), [])

    def test_reconcile_interrupted_and_prune_and_wakeup(self):
        self.assertIsNone(next_wakeup_at(self.db))
        t0 = 1_700_000_000.0
        job = create_job(self.db, parent_conv_id="p1", subline_conv_id="s1",
                         created_by="human", data=_job_input(max_retries=1), now=t0)
        run = claim_due_jobs(self.db, job["next_run_at"])[0]
        mark_run_started(self.db, run["id"], now=job["next_run_at"] + 1)
        rec = reconcile_interrupted_runs(self.db, now=job["next_run_at"] + 5, retry_delay_seconds=10)
        self.assertEqual((len(rec), rec[0]["status"], rec[0]["retry_after"]),
                         (1, "interrupted", job["next_run_at"] + 15))
        self.assertEqual(get_job(self.db, job["id"])["consecutive_failures"], 1)
        self.assertEqual(reconcile_interrupted_runs(self.db, now=job["next_run_at"] + 6), [])

        now = job["next_run_at"] + 100
        with self.db.lock, self.db.conn:
            for idx, age in enumerate((100 * 86_400, 10, 5, 1)):
                self.db.conn.execute(
                    "INSERT INTO cron_runs(id,job_id,parent_conv_id,subline_conv_id,trigger,"
                    "dry_run,attempt,status,scheduled_at,finished_at) VALUES (?,?,?,?,?,0,1,'success',?,?)",
                    (f"old-{idx}", job["id"], "p1", "s1", "schedule", now - age, now - age + 1),
                )
            self.db.conn.commit()
        self.assertEqual(prune_old_runs(self.db, job["id"], max_runs=2, max_age_days=90, now=now), 2)
        remaining = {
            r["id"] for r in self.db._exec("SELECT id FROM cron_runs WHERE job_id=?", (job["id"],)).fetchall()
        }
        self.assertEqual(remaining, {run["id"], "old-2", "old-3"})


if __name__ == "__main__":
    unittest.main()
