"""A row that says exited can always be restarted and detached, whatever memory still holds."""

import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from partyline.attachment_resume import resume_adapter
from partyline.attachment_start import start_attachment
from partyline.db import Db
from partyline.line_process_routes import detach_attachment
from partyline.resource_budget import GIB, Host
from partyline.runtime import ChatRuntime
from tests.test_server import FakeAdapter

WIRING = ("bind_role_delivery", "bind_connection_hint", "provision_connection")


class Leftover:
    """An earlier activation's adapter: fake liveness, a stop that may fail."""

    def __init__(self, owner, *, alive=True, stops=True):
        self.att = {"runtime_owner": owner}
        self.proc = SimpleNamespace(pid=4242)
        self._alive, self.stops, self.stopped = alive, stops, 0

    def alive(self):
        return self._alive

    async def stop(self):
        self.stopped += 1
        if not self.stops:
            raise RuntimeError("will not stop")
        self._alive = False


class Presence:
    def watch(self, adapter, *_args):
        return adapter

    def posting(self, *_args):
        return lambda *_body: None

    def statusing(self, _conv, _att, callback, name=""):
        return callback


class Exiting(FakeAdapter):
    """A short-lived emitter that is gone before start() returns."""

    async def start(self):
        await self.on_status("running")
        await self.on_status("exited")


class StaleLiveTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for name in WIRING:
            patcher = patch(f"partyline.attachment_wiring.{name}")
            patcher.start()
            self.addCleanup(patcher.stop)
        host = patch("partyline.resource_budget.host_resources",
                     return_value=Host(cpus=8, ram_bytes=8 * GIB))
        host.start()
        self.addCleanup(host.stop)
        self.group_alive = False  # fake group liveness: no test signals a real group
        group = patch("partyline.stale_live.process_group_alive", side_effect=lambda _pid: self.group_alive)
        group.start()
        self.addCleanup(group.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Db(f"{self.directory.name}/partyline.db")
        self.addCleanup(self.db.close)
        self.runtime = ChatRuntime(self.db)
        self.db.create_conversation("line", "Line")
        self.db.add_attachment("emit", "line", "idle-check", "raw", ["sh"], self.directory.name,
                               "old-owner")
        self.db.set_attachment_status("emit", "exited", "old-owner")
        self.adapter_class = FakeAdapter

    def make(self, _adapter, att, _post, status, **_kwargs):
        return self.adapter_class(att=att, on_status=status)

    def arguments(self):
        emitter = {"raw": {"capabilities": {"listens": False, "resume": False}}}
        return dict(runtime=self.runtime, adapter_metadata=emitter, make_adapter=self.make,
                    presence=Presence(), hook_url=lambda *_args: "hook")

    def stale(self, **kwargs):
        # The row's owner is not the leftover's: the exit callback could never match it.
        leftover = Leftover("another-owner", **kwargs)
        self.runtime.live["emit"] = leftover
        return leftover

    async def test_restart_replaces_a_dead_leftover_instead_of_refusing(self):
        leftover = self.stale(alive=False)
        result = await resume_adapter("emit", None, **self.arguments())
        self.assertEqual(leftover.stopped, 0)  # a dead leader's group id may be reused: no signal
        self.assertIs(self.runtime.live["emit"], result.adapter)
        self.assertEqual(self.db.get_attachment("emit")["status"], "running")

    async def test_restart_stops_a_still_running_leftover_by_its_own_stop(self):
        leftover = self.stale(alive=True)
        await resume_adapter("emit", None, **self.arguments())
        self.assertEqual(leftover.stopped, 1)
        self.assertIsNot(self.runtime.live["emit"], leftover)

    async def test_restart_names_the_pid_when_the_leftover_will_not_stop(self):
        leftover = self.stale(alive=True, stops=False)
        with self.assertRaises(HTTPException) as caught:
            await resume_adapter("emit", None, **self.arguments())
        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("pid 4242", caught.exception.detail)
        self.assertIn("end it by hand", caught.exception.detail)
        self.assertIs(self.runtime.live["emit"], leftover)

    async def test_a_dead_leader_is_never_signalled_even_if_its_group_id_exists(self):
        leftover = self.stale(alive=False)
        leftover.memory_scope = "partyline-process-" + "a" * 32 + ".scope"
        self.group_alive = True  # a reused group id: not evidence that it is ours
        with patch("partyline.process_exit.release_scope") as release:
            await resume_adapter("emit", None, **self.arguments())
        release.assert_called_once_with(leftover.memory_scope)
        self.assertEqual(leftover.stopped, 0)
        self.assertIsNot(self.runtime.live["emit"], leftover)

    async def test_survivors_stay_tracked_across_a_retry_until_they_are_gone(self):
        leftover = self.stale(alive=True)
        self.group_alive = True
        for _ in range(2):  # the leader dies on the first stop; the second try must not forget the group
            with self.assertRaises(HTTPException):
                await resume_adapter("emit", None, **self.arguments())
            self.assertIs(self.runtime.live["emit"], leftover)
        self.assertEqual(leftover.stopped, 1)
        self.group_alive = False
        await resume_adapter("emit", None, **self.arguments())
        self.assertIsNot(self.runtime.live["emit"], leftover)

    async def test_a_cancelled_stop_is_still_tracked_as_unconfirmed(self):
        import asyncio
        leftover = self.stale(alive=True)

        async def cancelled_after_sigterm():
            leftover._alive = False  # the leader dies; the caller is cancelled in the group wait
            raise asyncio.CancelledError

        leftover.stop = cancelled_after_sigterm
        self.group_alive = True
        with self.assertRaises(asyncio.CancelledError):
            await resume_adapter("emit", None, **self.arguments())
        with self.assertRaises(HTTPException):
            await resume_adapter("emit", None, **self.arguments())
        self.assertIs(self.runtime.live["emit"], leftover)
        self.group_alive = False
        await resume_adapter("emit", None, **self.arguments())
        self.assertIsNot(self.runtime.live["emit"], leftover)

    async def test_a_leader_that_exits_before_the_stop_task_runs_gets_no_signal(self):
        leftover = self.stale(alive=True)
        real_stop = leftover.stop

        async def late_stop():
            await real_stop()

        leftover.stop = late_stop
        with patch("partyline.stale_live.asyncio.wait_for", side_effect=self.exit_then_run(leftover)):
            await resume_adapter("emit", None, **self.arguments())
        self.assertEqual(leftover.stopped, 0)

    @staticmethod
    def exit_then_run(leftover):
        async def wait_for(awaitable, timeout):
            leftover._alive = False  # the leader exits after the check, before the stop task starts
            return await awaitable
        return wait_for

    async def test_a_leader_that_exits_while_ownership_is_recorded_gets_no_signal(self):
        leftover = self.stale(alive=True)

        def exits_while_recording(*_args):
            leftover._alive = False

        with patch("partyline.tmp_owners.record", side_effect=exits_while_recording):
            await resume_adapter("emit", None, **self.arguments())
        self.assertEqual(leftover.stopped, 0)

    async def test_a_closed_windows_job_needs_no_process_group(self):
        leftover = self.stale(alive=False)
        leftover._windows = SimpleNamespace()
        with patch("partyline.stale_live.process_group_alive", side_effect=AttributeError("killpg")) as group:
            await resume_adapter("emit", None, **self.arguments())
        group.assert_not_called()
        self.assertEqual(leftover.stopped, 0)

    async def test_a_running_windows_console_is_stopped_by_its_own_close(self):
        leftover = self.stale(alive=True)
        leftover._windows = SimpleNamespace()
        with patch("partyline.stale_live.process_group_alive", side_effect=AttributeError("killpg")) as group:
            await resume_adapter("emit", None, **self.arguments())
        group.assert_not_called()
        self.assertEqual(leftover.stopped, 1)

    async def test_restart_keeps_the_entry_when_stop_leaves_the_group_running(self):
        leftover = self.stale(alive=True)
        self.group_alive = True
        with self.assertRaises(HTTPException):
            await resume_adapter("emit", None, **self.arguments())
        self.assertEqual(leftover.stopped, 1)
        self.assertIs(self.runtime.live["emit"], leftover)

    async def test_a_live_row_with_a_live_adapter_is_still_refused(self):
        self.db.set_attachment_status("emit", "running", "old-owner")
        leftover = Leftover("old-owner")
        self.runtime.live["emit"] = leftover
        with self.assertRaises(HTTPException) as caught:
            await resume_adapter("emit", None, **self.arguments())
        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("is already live; nothing to resume", caught.exception.detail)
        self.assertEqual(leftover.stopped, 0)
        self.assertIs(self.runtime.live["emit"], leftover)

    async def test_detach_clears_the_leftover_of_an_exited_row(self):
        leftover = self.stale(alive=False)
        self.assertEqual(await detach_attachment(self.runtime, "emit", survivors=False), {"ok": True})
        self.assertEqual(leftover.stopped, 0)
        self.assertNotIn("emit", self.runtime.live)
        self.assertEqual(self.db.get_attachment("emit")["status"], "detached")

    async def test_detach_stops_a_running_leftover_of_an_exited_row(self):
        leftover = self.stale(alive=True)
        await detach_attachment(self.runtime, "emit", survivors=False)
        self.assertEqual(leftover.stopped, 1)
        self.assertNotIn("emit", self.runtime.live)

    async def test_detach_reports_a_leftover_that_will_not_stop(self):
        self.stale(alive=True, stops=False)
        with self.assertRaises(HTTPException) as caught:
            await detach_attachment(self.runtime, "emit", survivors=False)
        self.assertIn("by hand", caught.exception.detail)
        self.assertIn("emit", self.runtime.live)

    async def test_a_process_that_exits_during_resume_is_not_left_in_live(self):
        self.adapter_class = Exiting
        await resume_adapter("emit", None, **self.arguments())
        self.assertNotIn("emit", self.runtime.live)
        self.assertEqual(self.db.get_attachment("emit")["status"], "exited")
        await resume_adapter("emit", None, **self.arguments())  # restartable, not "already live"

    async def start_with_lost_claim(self, during_start):
        self.db.set_attachment_status("emit", "starting", "old-owner")
        att = self.db.get_attachment("emit")
        adapter = FakeAdapter(att=att)

        async def invalidate():
            self.db._exec("UPDATE attachments SET runtime_owner=NULL, status='exited' WHERE id='emit'")

        async def prepare(runtime, attachment):
            self.assertTrue(runtime.resume_locks["emit"].locked())
            if not during_start:
                await invalidate()

        adapter.start = AsyncMock(side_effect=invalidate)
        with patch("partyline.screen_workflow_skills.prepare_attachment", prepare), \
             self.assertRaises(HTTPException) as conflict:
            await start_attachment(att, runtime=self.runtime, presence=Presence(),
                                   make_adapter=lambda *args, **kwargs: adapter, hook_url=lambda *_: "hook")
        self.assertEqual(conflict.exception.status_code, 409)
        self.assertNotIn("emit", self.runtime.live)
        self.assertNotIn("emit", self.runtime.first_hello_pending)
        self.assertFalse(self.runtime.resume_locks["emit"].locked())
        return adapter

    async def test_lost_reservation_before_spawn_never_starts_a_process(self):
        adapter = await self.start_with_lost_claim(during_start=False)
        adapter.start.assert_not_awaited()

    async def test_lost_reservation_inside_start_stops_the_process(self):
        adapter = await self.start_with_lost_claim(during_start=True)
        adapter.start.assert_awaited_once()
        self.assertTrue(adapter.stopped)

    async def test_adapter_displaced_during_start_is_stopped_without_losing_its_replacement(self):
        self.db.set_attachment_status("emit", "starting", "old-owner")
        att = self.db.get_attachment("emit")
        adapter = FakeAdapter(att=att)
        replacement = Leftover("new-owner")

        async def replace():
            self.runtime.live["emit"] = replacement
            self.db._exec("UPDATE attachments SET runtime_owner='new-owner' WHERE id='emit'")

        adapter.start = replace
        with self.assertRaises(HTTPException) as conflict:
            await start_attachment(att, runtime=self.runtime, presence=Presence(),
                                   make_adapter=lambda *args, **kwargs: adapter, hook_url=lambda *_: "hook")
        self.assertEqual(conflict.exception.status_code, 409)
        self.assertTrue(adapter.stopped)
        self.assertIs(self.runtime.live["emit"], replacement)
        self.assertEqual(replacement.stopped, 0)

    async def test_a_process_that_exits_during_first_start_is_not_left_in_live(self):
        self.adapter_class = Exiting
        self.db.set_attachment_status("emit", "starting", "old-owner")
        att = self.db.get_attachment("emit")
        with patch("partyline.attachment_start.prepare_attachment"), \
             patch("partyline.attachment_start.attachment_response", new=AsyncMock(return_value={})), \
             patch("partyline.attachment_start.attach_memory_usage", side_effect=lambda r, _u: r), \
             patch("partyline.context_epoch.start_fresh_context"), \
             patch("partyline.screen_workflow_skills.prepare_attachment", new=AsyncMock()):
            await start_attachment(att, runtime=self.runtime, presence=Presence(),
                                   make_adapter=self.make, hook_url=lambda *_args: "hook")
        self.assertNotIn("emit", self.runtime.live)
        self.assertEqual(self.db.get_attachment("emit")["status"], "exited")
        await detach_attachment(self.runtime, "emit", survivors=False)
