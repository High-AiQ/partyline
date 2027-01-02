"""A failure held back for its retry is not news yet, and must not be mistaken for old news."""

from partyline.cron_finish import finish_run
from partyline.cron_run_queue import list_runs, queue_run
from tests.cron_fixture import CronFixture


class CronRetryNewsTest(CronFixture):
    async def test_a_first_failure_held_for_a_retry_is_still_news_when_it_repeats(self):
        job, run, _worker = await self.running(max_retries=1, notify_on="on_change", wake_captain="on_change")
        await finish_run(self.runtime, run["id"], "timed_out", now=self.now)
        self.assertEqual(self.pushes, [])
        self.now += 60
        await self.settle()
        retry = self.latest(job)
        self.assertEqual((retry["trigger"], retry["previous_status"]), ("retry", None))
        await finish_run(self.runtime, retry["id"], "timed_out", now=self.now)
        self.assertEqual(len(self.pushes), 1)
        self.assertIn("status_changed: true (previous: none)", self.said("root")[-1])
        again = queue_run(self.db, job["id"], now=self.now + 1)
        self.assertEqual(again["previous_status"], "timed_out")
        await self.settle()
        await finish_run(self.runtime, again["id"], "timed_out", now=self.now)
        queue_run(self.db, job["id"], now=self.now + 2)
        await self.settle()
        await finish_run(self.runtime, self.latest(job)["id"], "fail", now=self.now)
        self.assertEqual([event.status for _line, event in self.pushes], ["timed_out", "fail"])

    async def test_a_run_started_before_the_retry_is_judged_against_what_was_announced(self):
        job, run, _worker = await self.running(max_retries=1, notify_on="on_change")
        await finish_run(self.runtime, run["id"], "timed_out", now=self.now)
        other = queue_run(self.db, job["id"], now=self.now + 1)
        self.assertIsNone(other["previous_status"])
        await self.settle()
        self.now += 60
        await self.settle()  # the retry is skipped, so this run alone carries the news
        await finish_run(self.runtime, other["id"], "fail", now=self.now)
        self.assertEqual(len(self.pushes), 1)

    async def test_a_dry_run_postpones_a_retry_instead_of_swallowing_it(self):
        job, run, _worker = await self.running(max_retries=1, notify_on="on_change")
        await finish_run(self.runtime, run["id"], "timed_out", now=self.now)
        dry = queue_run(self.db, job["id"], dry_run=True, now=self.now + 1)
        await self.settle()
        self.now += 60
        self.assertGreater(await self.settle(), 1)
        self.assertEqual(len(list_runs(self.db, job["id"])), 2)
        await finish_run(self.runtime, dry["id"], "cancelled", now=self.now)
        self.now += 60
        await self.settle()
        retry = self.latest(job)
        self.assertEqual((retry["trigger"], retry["status"]), ("retry", "running"))
        self.assertIsNone(retry["previous_status"])

    async def test_a_job_that_always_hangs_is_announced_even_when_its_schedule_overtakes_each_retry(self):
        job, run, _worker = await self.running(max_retries=1)
        for told in (0, 1):  # the newer run uses up the retry it displaced
            await finish_run(self.runtime, run["id"], "timed_out", now=self.now)
            self.assertEqual(len(self.pushes), told)
            self.now += 30
            run = queue_run(self.db, job["id"], now=self.now)
            await self.settle()
            self.now += 30
            await self.settle()  # the retry comes due while the newer run is active
        skipped = [item for item in list_runs(self.db, job["id"]) if item["status"] == "skipped_overlap"]
        self.assertEqual(len(skipped), 1)
