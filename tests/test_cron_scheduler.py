"""When runs start, how each one ends, and who hears about it."""

import asyncio
import unittest
from unittest.mock import patch

from partyline import cron_scheduler, server
from partyline.adapters.briefing import BRIEFING, HELLO, fresh_checkpoint_briefing
from partyline.cron_contracts import CronReportIn
from partyline.cron_finish import finish_run, handle_cron_report
from partyline.cron_run_queue import active_runs, get_run, list_runs, queue_run
from partyline.cron_scheduler import NUDGE, CronScheduler
from partyline.cron_store import toggle_job
from partyline.presence import Presence
from tests.cron_fixture import CronFixture


class CronStartTest(CronFixture):
    async def test_a_due_job_starts_a_fresh_process_even_with_no_captain_running(self):
        job = await self.job()
        self.captain_leaves()
        self.db.add_message(job["subline_conv_id"], "human", "user", "old history")
        self.assertGreater(await self.settle(), 0)
        self.assertEqual(list_runs(self.db, job["id"]), [])
        self.now = self.fresh(job)["next_run_at"]
        await self.settle()
        run = self.latest(job)
        self.assertEqual((run["status"], run["trigger"]), ("running", "schedule"))
        att = self.db.get_attachment(run["attachment_id"])
        self.assertEqual((att["conv_id"], att["preset"], att["cwd"]),
                         (job["subline_conv_id"], "builder", self.repo))
        briefing = self.briefings[att["id"]]
        for text in ("Read the config", run["id"], "last_state", "cron_report", "dry_run: false"):
            self.assertIn(text, briefing)
        self.assertNotIn("old history", briefing)
        self.assertGreater(att["last_seen"], 0)
        self.assertTrue(any("cron run started" in body for body in self.said(job["subline_conv_id"])))

    async def test_each_run_gets_its_own_process_and_context_epoch(self):
        job, first, _worker = await self.running()
        await finish_run(self.runtime, first["id"], "cancelled")
        queue_run(self.db, job["id"], now=self.now + 1)
        await self.settle()
        second = self.latest(job)
        self.assertNotEqual(second["attachment_id"], first["attachment_id"])
        epochs = self.db._exec("SELECT attachment_id FROM attachment_context_epochs").fetchall()
        self.assertLessEqual({first["attachment_id"], second["attachment_id"]},
                             {row["attachment_id"] for row in epochs})

    async def test_a_start_that_cannot_work_fails_once_and_is_not_retried(self):
        job = await self.job()
        self.db.delete_preset("builder")
        queue_run(self.db, job["id"], now=self.now)
        with self.assertLogs("partyline.cron_scheduler", "WARNING"):
            await self.settle()
        run = self.latest(job)
        self.assertEqual((run["status"], run["error_reason"], run["retry_after"]),
                         ("fail", "misconfigured", None))
        self.assertEqual(len(self.pushes), 1)

    async def test_a_host_failure_at_start_is_retried_before_anyone_is_told(self):
        job = await self.job(max_retries=1)
        queue_run(self.db, job["id"], now=self.now)

        async def refuse(att, **_kwargs):
            self.db.set_attachment_status(att["id"], "exited", att["runtime_owner"])
            raise RuntimeError("no memory")

        with patch.object(server, "_start_attachment", refuse), \
                self.assertLogs("partyline.cron_scheduler", "WARNING"):
            await self.settle()
        run = self.latest(job)
        self.assertEqual((run["status"], run["error_reason"]), ("interrupted", "start_failed"))
        self.assertEqual(self.pushes, [])
        self.now = run["retry_after"]
        await self.settle()
        self.assertEqual((self.latest(job)["status"], self.latest(job)["attempt"]), ("running", 2))

    async def test_a_run_stopped_while_its_process_starts_leaves_no_process(self):
        job = await self.job()
        run = queue_run(self.db, job["id"], now=self.now)
        entered, real = asyncio.Event(), self.start

        async def slow(att, **kwargs):
            await real(att, **kwargs)
            entered.set()
            await asyncio.Event().wait()

        with patch.object(server, "_start_attachment", slow):
            self.scheduler.tick()
            await entered.wait()
            await finish_run(self.runtime, run["id"], "cancelled")
            task = self.scheduler.tasks[run["id"]]
            self.scheduler.tick()
            await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(task.cancelled())
        att = self.db.get_attachment(get_run(self.db, run["id"])["attachment_id"])
        self.assertEqual(att["status"], "detached")


class CronBriefingTest(unittest.TestCase):
    def test_a_run_gets_its_job_and_no_hello_turn_that_would_end_it(self):
        att = {"fresh_checkpoint": "THE JOB"}
        self.assertIn(HELLO, BRIEFING)
        self.assertIn(HELLO, fresh_checkpoint_briefing(BRIEFING, att))
        run = fresh_checkpoint_briefing(BRIEFING, att | {"cron_reports_dir": "/reports"})
        self.assertNotIn(HELLO, run)
        self.assertTrue(run.endswith("THE JOB"))


class CronEndTest(CronFixture):
    async def report(self, principal, **values):
        body = CronReportIn(**{"status": "success", "summary": "ok"} | values)
        return await handle_cron_report(self.runtime, principal.attachment_id, body)

    async def test_a_report_records_pushes_once_and_wakes_the_captain(self):
        job, run, worker = await self.running()
        self.now += 30
        result = await self.report(worker, status="warning", summary="disk 91% @captain", state={"at": 7},
                                   findings=[{"id": "disk", "severity": "warning", "title": "Disk"}])
        self.assertEqual((result["notified"], result["woke_captain"]), (True, True))
        self.assertTrue(result["run"]["notified"])
        conv_id, event = self.pushes[0]
        self.assertEqual((conv_id, event.severity, event.group, event.deep_link),
                         ("root", "warning", f"cron:{job['id']}", f"/#/c/{job['subline_conv_id']}"))
        wake = self.said("root")[-1]
        for text in ("@captain ", run["id"], "status_changed: true", "consecutive_failures: 0",
                     "duration_s: 30", "notified: true", '"id":"disk"', "disk 91% ＠captain"):
            self.assertIn(text, wake)
        self.assertEqual(self.fresh(job)["state"], {"at": 7})
        with self.assertRaises(LookupError):
            await self.report(worker)
        self.now += 10_000
        await self.settle()
        self.assertEqual(len(self.pushes), 1)

    async def test_a_detached_captain_gets_the_result_without_being_rung(self):
        _job, _run, worker = await self.running()
        self.captain_leaves()
        self.assertFalse((await self.report(worker))["woke_captain"])
        self.assertTrue(self.said("root")[-1].startswith("⏱ cron"))

    async def test_a_dry_run_never_pushes_or_moves_the_jobs_history(self):
        job, _run, worker = await self.running(dry_run=True)
        self.assertIn("dry_run: true", self.briefings[worker.attachment_id])
        result = await self.report(worker, status="fail", state={"at": 9}, notify=True)
        self.assertEqual((result["notified"], self.pushes), (False, []))
        self.assertEqual((self.fresh(job)["state"], self.fresh(job)["last_run_status"]), ({}, None))

    async def test_policies_decide_who_hears(self):
        _job, _run, worker = await self.running(notify_on="errors_only", wake_captain="never")
        before = len(self.said("root"))
        result = await self.report(worker)
        self.assertEqual((result["notified"], result["woke_captain"]), (False, False))
        self.assertEqual((self.pushes, len(self.said("root"))), ([], before))

    async def test_a_finished_turn_without_a_report_fails_after_a_short_grace(self):
        job, run, worker = await self.running()
        self.turn(worker.attachment_id, working=True)
        self.assertEqual(await self.settle(), 480)
        self.turn(worker.attachment_id, working=False)
        self.now += 10
        self.assertEqual(await self.settle(), 5)
        self.now += 1
        self.db.add_message(job["subline_conv_id"], worker.name, "agent", "all looks fine")
        self.now = self.db._exec("SELECT MAX(created_at) FROM messages").fetchone()[0]
        self.db._exec("UPDATE cron_runs SET started_at=? WHERE id=?", (self.now - 20, run["id"]))
        self.scheduler.quiet_since[run["id"]] = self.now - 5
        await self.settle()
        run = get_run(self.db, run["id"])
        self.assertEqual((run["status"], run["error_reason"]), ("fail", "missing_cron_report"))
        self.assertIn("all looks fine", run["summary"])
        self.assertEqual(self.db.get_attachment(worker.attachment_id)["status"], "detached")
        self.assertEqual(len(self.pushes), 1)

    async def test_a_process_that_has_had_no_turn_yet_is_not_finished(self):
        _job, run, worker = await self.running()
        self.turn(worker.attachment_id, working=False)
        self.runtime.presence.counts.pop(worker.attachment_id)
        self.now += 60
        await self.settle()
        self.assertNotIn(run["id"], self.scheduler.quiet_since)

    async def test_a_process_that_exits_without_a_report_fails(self):
        _job, run, worker = await self.running()
        self.db.set_attachment_status(worker.attachment_id, "exited",
                                      self.db.get_attachment(worker.attachment_id)["runtime_owner"])
        await self.settle()
        self.now += 5
        await self.settle()
        self.assertEqual(get_run(self.db, run["id"])["error_reason"], "missing_cron_report")

    async def test_one_private_nudge_at_80_percent_then_the_limit(self):
        job, run, worker = await self.running(timeout_seconds=100, max_retries=1)
        self.now += 79
        self.assertAlmostEqual(await self.settle(), 1)
        self.now += 1
        self.assertAlmostEqual(await self.settle(), 20)
        await self.settle()
        nudges = self.db._exec("SELECT * FROM messages WHERE body LIKE ?", (f"%{NUDGE}%",)).fetchall()
        self.assertEqual([(row["conv_id"], row["audience_attachment_id"]) for row in nudges],
                         [(job["subline_conv_id"], worker.attachment_id)])
        self.now += 20
        await self.settle()
        run = get_run(self.db, run["id"])
        self.assertEqual((run["status"], run["retry_after"]), ("timed_out", self.now + 60))
        self.assertEqual(self.db.get_attachment(worker.attachment_id)["status"], "detached")
        self.assertEqual(self.pushes, [])
        self.now += 60
        await self.settle()
        self.assertEqual(self.latest(job)["attempt"], 2)
        self.now += 100
        await self.settle()
        self.assertEqual((self.latest(job)["status"], self.latest(job)["retry_after"]), ("timed_out", None))
        self.assertEqual([event.severity for _line, event in self.pushes], ["error"])

    async def test_a_nudge_that_hangs_does_not_outlive_the_limit(self):
        _job, run, _worker = await self.running(timeout_seconds=100, max_retries=0)

        async def hang(*_args, **_kwargs):
            await asyncio.Event().wait()

        self.now += 80
        with patch.object(cron_scheduler, "post_private", hang):
            self.scheduler.tick()
            await asyncio.sleep(0)
            self.now += 20
            await self.settle()
        self.assertEqual(get_run(self.db, run["id"])["status"], "timed_out")


class CronRestartTest(CronFixture):
    async def test_runs_left_by_a_restart_retry_first_and_are_announced_last(self):
        job, run, _worker = await self.running(max_retries=1)
        for expected in (0, 1):
            self.scheduler = CronScheduler(self.runtime, clock=lambda: self.now)
            self.scheduler.start()
            await self.settle()
            self.assertEqual(self.latest(job)["status"], "interrupted")
            self.assertEqual(len(self.pushes), expected)
            self.now += 60
            await self.settle()
        self.assertEqual([item["attempt"] for item in list_runs(self.db, job["id"])], [2, 1])

    async def test_the_loop_wakes_on_a_change_and_stops_cleanly(self):
        job = await self.job()
        toggle_job(self.db, job["id"], False)
        loop = asyncio.create_task(cron_scheduler.run(self.runtime, clock=lambda: self.now))
        await asyncio.sleep(0)
        run = queue_run(self.db, job["id"], now=self.now)
        async with asyncio.timeout(5):
            while get_run(self.db, run["id"])["status"] != "running" or not self.briefings:
                await asyncio.sleep(0)
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
        self.assertEqual(len(active_runs(self.db)), 1)

    async def test_the_end_of_a_real_turn_wakes_the_loop_without_any_deadline(self):
        presence = Presence(self.runtime)
        job = await self.job()
        with patch.object(cron_scheduler, "REPORT_GRACE_SECONDS", 0):
            loop = asyncio.create_task(cron_scheduler.run(self.runtime, clock=lambda: self.now))
            await asyncio.sleep(0)
            run = queue_run(self.db, job["id"], now=self.now)
            try:
                async with asyncio.timeout(5):
                    while not self.briefings:
                        await asyncio.sleep(0)
                    ident = get_run(self.db, run["id"])["attachment_id"]
                    presence.register(ident, "receipt")
                    await presence.began(job["subline_conv_id"], ident)
                    for _ in range(50):
                        await asyncio.sleep(0)
                    self.assertEqual(get_run(self.db, run["id"])["status"], "running")
                    await presence.ended(job["subline_conv_id"], ident)
                    while get_run(self.db, run["id"])["status"] == "running":
                        await asyncio.sleep(0)
            finally:
                loop.cancel()
                await asyncio.gather(loop, return_exceptions=True)
        self.assertEqual(get_run(self.db, run["id"])["error_reason"], "missing_cron_report")

    async def test_a_retry_due_during_another_run_is_skipped_and_never_spins(self):
        job, run, _worker = await self.running(max_retries=1)
        await finish_run(self.runtime, run["id"], "timed_out", now=self.now)
        queue_run(self.db, job["id"], now=self.now)
        await self.settle()
        self.now += 60
        self.assertGreater(await self.settle(), 1)
        self.assertEqual(sorted(item["status"] for item in list_runs(self.db, job["id"])),
                         ["running", "skipped_overlap", "timed_out"])
        self.assertEqual(active_runs(self.db)[0]["trigger"], "manual")
