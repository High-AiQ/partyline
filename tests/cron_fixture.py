"""A captained line with cron routes, a fake clock and no real process, push or wait."""

from types import SimpleNamespace
from unittest.mock import patch

from partyline import cron_finish, cron_service
from partyline.conversation_archive import register_archive_route
from partyline.cron_contracts import CronJobIn
from partyline.cron_routes import cron_router
from partyline.cron_scheduler import CronScheduler
from partyline.cron_store import get_job
from partyline.cron_run_queue import get_run, list_runs, queue_run
from partyline.line_process_routes import register_line_process_routes
from tests.orchestrator_fixture import TaskFixture

START = 1_800_000_000.0
JOB = {"name": "Nightly check", "schedule": "0 3 * * *", "timezone": "UTC", "preset": "builder",
       "instructions": "# Check\n\nRead the config and report drift."}


class CronFixture(TaskFixture):
    def setUp(self):
        super().setUp()
        self.now = START
        self.app.include_router(cron_router(self.runtime))
        register_line_process_routes(self.app, self.runtime)
        register_archive_route(self.app, None)
        self.pushes = []

        async def push(_db, conv_id, event):
            self.pushes.append((conv_id, event))
            return {"notified": True}

        for target in (patch.object(cron_finish, "dispatch_notification", push),
                       patch("partyline.cron_store_runs.time.time", lambda: self.now),
                       patch("partyline.cron_run_queue.time.time", lambda: self.now)):
            target.start()
            self.addCleanup(target.stop)
        self.briefings = {}
        self.url = "/api/conversations/root/crons"
        self.scheduler = CronScheduler(self.runtime, clock=lambda: self.now)

    async def start(self, att, **kwargs):
        if kwargs.get("checkpoint"):
            self.briefings[att["id"]] = kwargs["checkpoint"]
        return await super().start(att, **kwargs)

    async def job(self, **values):
        return await cron_service.create(self.runtime, "root", CronJobIn(**JOB | values), self.human)

    async def settle(self):
        """One scheduler pass, then everything it started."""
        delay = self.scheduler.tick()
        while self.scheduler.tasks:
            for task in list(self.scheduler.tasks.values()):
                await task
        return delay

    async def running(self, **values):
        """A job with one run whose process is up; returns job, run and the process's principal."""
        dry_run = values.pop("dry_run", False)
        job = await self.job(**values)
        run = queue_run(self.db, job["id"], dry_run=dry_run, now=self.now)
        await self.settle()
        run = get_run(self.db, run["id"])
        self.assertEqual(run["status"], "running")
        return job, run, self.principal(run["attachment_id"])

    def captain_leaves(self):
        self.db.set_attachment_status("captain", "exited", "owner")
        self.runtime.live.pop("captain")

    def latest(self, job):
        return list_runs(self.db, job["id"])[0]

    def fresh(self, job):
        return get_job(self.db, job["id"])

    def said(self, conv_id):
        return [row["body"] for row in self.db._exec(
            "SELECT body FROM messages WHERE conv_id=? ORDER BY id", (conv_id,)).fetchall()]

    def turn(self, attachment_id, *, working):
        """What the presence tracker knows about a CLI that proves its turns."""
        self.runtime.presence = SimpleNamespace(
            completion=lambda _ident: "receipt", is_working=lambda _ident: working,
            counts={attachment_id: 1}, queue=SimpleNamespace(held_count=lambda _ident: 0))
