"""The server-owned delivery history passed into resumable adapters."""

import tempfile
import unittest
import asyncio
from datetime import UTC, datetime
import hashlib
import os
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from partyline.adapters.base import Adapter
from partyline.attachment_resume import (
    TranscriptDeliveryRecord,
    delivered_bodies,
    delivered_history,
    mark_transcript_delivery,
)
from partyline.db import Db
from partyline.runtime import ChatRuntime
from partyline.attachment_resume import resume_adapter
from partyline.resource_budget import GIB, Host, claim_resume
from partyline.write_set_routes import add_write_grant
from tests.test_server import FakeAdapter

STARTED_AT = datetime(2026, 9, 25, 10, 14, 52, tzinfo=UTC).timestamp()


class DeliveredBodiesTest(unittest.TestCase):
    def test_history_belongs_to_one_attachment_lifetime_and_line(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Db(f"{directory}/partyline.db")
            db.create_conversation("line-a", "A")
            db.create_conversation("line-b", "B")
            db.add_message("line-a", "grok", "agent", "from an older attachment")
            attachment = db.add_attachment(
                "att", "line-a", "grok", "grok", ["grok"], directory
            )
            db.add_message("line-a", "grok", "agent", "first")
            db.add_message("line-a", "other", "agent", "not this attachment")
            db.add_message("line-a", "grok", "system", "not agent speech")
            db.add_message("line-b", "grok", "agent", "wrong line")
            db.add_message("line-a", "grok", "agent", "second")

            self.assertEqual(delivered_bodies(db, attachment), ["first", "second"])
            db.close()

    def test_resume_relay_is_recorded_outside_normal_speech_order(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/partyline.db"
            db = Db(path)
            db.create_conversation("line", "Line")
            attachment = db.add_attachment(
                "att", "line", "grok", "grok", ["grok"], directory, "owner"
            )
            db.add_message("line", "grok", "agent", "normal before")
            db.add_message(
                "line", "system", "system",
                "@grok: relaying 1 message(s) that never reached this line before now "
                "— they may answer an older state of it",
            )
            db.add_message("line", "grok", "agent", "late transcript record")

            self.assertTrue(mark_transcript_delivery(
                db, attachment, "owner", b"record fingerprint", "late transcript record"
            ))
            history = delivered_history(db, attachment)

            self.assertEqual(history.bodies, ["normal before"])
            self.assertEqual(history.transcript_records, [
                TranscriptDeliveryRecord(b"record fingerprint", "late transcript record")
            ])
            self.assertEqual(history.legacy_relayed_bodies, [])
            db.close()

            reopened = Db(path)
            self.addCleanup(reopened.close)
            persisted = delivered_history(reopened, reopened.get_attachment("att"))
            self.assertEqual(persisted.transcript_records, [
                TranscriptDeliveryRecord(b"record fingerprint", "late transcript record")
            ])
            reopened.delete_conversation("line")
            count = reopened.conn.execute(
                "SELECT COUNT(*) FROM transcript_delivery_records"
            ).fetchone()[0]
            self.assertEqual(count, 0)

    def test_old_resume_notices_recover_the_marker_after_upgrade(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Db(f"{directory}/partyline.db")
            self.addCleanup(db.close)
            db.create_conversation("line", "Line")
            attachment = db.add_attachment(
                "att", "line", "grok", "grok", ["grok"], directory
            )
            db.add_message("line", "grok", "agent", "normal before")
            for _ in range(3):
                db.add_message(
                    "line", "system", "system",
                    "@grok: relaying 1 message(s) that never reached this line before now "
                    "— they may answer an older state of it",
                )
                db.add_message("line", "grok", "agent", "same stale record")
            db.add_message("line", "grok", "agent", "normal after")

            history = delivered_history(db, attachment)

            self.assertEqual(history.bodies, ["normal before", "normal after"])
            self.assertEqual(history.legacy_relayed_bodies, ["same stale record"] * 3)

    def test_stale_owner_cannot_mark_a_transcript_record(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Db(f"{directory}/partyline.db")
            self.addCleanup(db.close)
            db.create_conversation("line", "Line")
            attachment = db.add_attachment(
                "att", "line", "grok", "grok", ["grok"], directory, "current"
            )
            db.add_message("line", "grok", "agent", "speech")

            self.assertFalse(mark_transcript_delivery(
                db, attachment, "stale", b"fingerprint", "speech"
            ))
            self.assertEqual(delivered_history(db, attachment).transcript_records, [])


class AttachmentResumeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.host_patch = patch(
            "partyline.resource_budget.host_resources",
            return_value=Host(cpus=8, ram_bytes=8 * GIB),
        )
        self.host_patch.start()
        self.addCleanup(self.host_patch.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.db = Db(f"{self.directory.name}/partyline.db")
        self.runtime = ChatRuntime(self.db)
        self.db.create_conversation("line", "Line")
        self.db.add_attachment("one", "line", "luna", "fake", ["fake"], self.directory.name)
        self.db._exec("UPDATE attachments SET status='exited' WHERE id='one'")
        self.grant = os.path.join(self.directory.name, "granted")
        add_write_grant(self.db, "line", self.grant, "person")
        self.captured = {}

    async def asyncTearDown(self):
        self.db.close()
        self.directory.cleanup()

    def make_adapter(self, _adapter, att, *_args, **_kwargs):
        self.captured["write_grants"] = att.get("write_grants")
        self.captured["att"] = att
        self.captured["briefing"] = Adapter(att, lambda *_: None, lambda *_: None).briefing()
        return FakeAdapter(att=att)

    class _Presence:
        def watch(self, adapter, *_args):
            return adapter

        def posting(self, *_args):
            return lambda _body: None

        def statusing(self, *_args, **_kwargs):
            return lambda _status: None

    def resume_arguments(self, make_adapter=None):
        return dict(
            runtime=self.runtime,
            adapter_metadata={"fake": {"capabilities": {"resume": True}}},
            make_adapter=make_adapter or self.make_adapter,
            presence=self._Presence(),
            hook_url=lambda *_args: "hook",
        )

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_real_resume_suppresses_staged_backlog_during_a_wake(self, *_mocks):
        from partyline.resume_continuation import drain, resume_with_backlog
        old = self.db.add_message("line", "greg", "human", "@luna older")
        await self.db.queue_delivery_ids("one", [old["id"]], None)
        receipt = asyncio.Event()
        staged = []

        def make(*args, **kwargs):
            adapter = self.make_adapter(*args, **kwargs)
            adapter.stage_startup_delivery = lambda messages: (staged.extend(messages) or True)
            adapter.wait_startup_delivery_received = receipt.wait
            return adapter

        async def post_during_start(*_args):
            new = self.db.add_message("line", "greg", "human", "@luna newer")
            adapter = self.runtime.live["one"]
            await self.runtime.deliver_pending("line", self.db.get_attachment("one"), adapter)
            self.assertEqual([m["id"] for m in adapter.deliveries[0]], [new["id"]])
            self.assertEqual(self.db.get_attachment("one")["last_seen"], 0)
            flush, *_ = self.runtime.held_wake_hooks("line", "one", "luna")
            self.assertFalse(await flush([old["id"]]))
            self.assertEqual(len(adapter.deliveries), 1)

        async def resume(ident, pending):
            return await resume_adapter(ident, pending, **self.resume_arguments(make))

        with patch.object(self.runtime, "post_message", side_effect=post_during_start):
            await resume_with_backlog(self.runtime, "one", resume)
        self.assertEqual([m["id"] for m in staged], [old["id"]])
        receipt.set()
        await asyncio.wait_for(drain(), .5)
        self.assertEqual(self.db.queued_delivery_ids("one"), [])
        self.assertEqual(self.db.get_attachment("one")["last_seen"], old["id"] + 1)

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_startup_backlog_is_registered_before_adapter_starts(self, *_mocks):
        message = self.db.add_message("line", "greg", "human", "@luna older")
        def make(*args, **kwargs):
            adapter = self.make_adapter(*args, **kwargs)
            async def start():
                self.assertEqual(
                    self.runtime._live_uncredited("one", adapter.att["runtime_owner"]),
                    {message["id"]},
                )
            adapter.start = start
            return adapter
        await resume_adapter("one", [message], **self.resume_arguments(make))

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_non_listener_restarts_fresh_in_automatic_plan(self, *_mocks):
        from partyline.reattach import ReattachCoordinator, create_restart_plan
        from partyline.contracts import RestartPlanRequest
        metadata = {"raw": {"capabilities": {"listens": False, "resume": False}}}
        self.db._exec("UPDATE attachments SET adapter='raw', status='running' WHERE id='one'")
        self.runtime.live["one"] = object()
        plan = create_restart_plan(self.runtime, metadata,
                                   RestartPlanRequest(conversation_id="line", mode="automatic"))
        self.assertEqual([att.id for att in plan.attachments], ["one"])
        self.runtime.live.clear()
        self.db._exec("UPDATE attachments SET status='exited' WHERE id='one'")
        self.db.add_message("line", "greg", "human", "@luna input from before restart")
        arguments = self.resume_arguments()
        arguments["adapter_metadata"] = metadata
        async def restart(ident, pending):
            self.assertEqual(pending, [])
            result = await resume_adapter(ident, pending, **arguments)
            result.adapter.wait_ready = AsyncMock(side_effect=AssertionError("raw has no session"))
            return result
        result = await ReattachCoordinator(self.runtime, restart).run_automatic()
        self.assertEqual(result.ready, ("luna",))
        att = self.captured["att"]
        self.assertFalse(att["resume"])
        self.assertIsNone(att["cli_session"])
        self.assertEqual(att["command"], ["fake"])
        self.assertEqual(att["cwd"], self.directory.name)
        self.assertEqual(att["name"], "luna")

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_resume_loads_fence_and_history_off_loop(self, *_mocks):
        import threading
        from partyline.attachment_resume import delivered_history
        main = threading.get_ident()
        threads = []
        def fence(_db, _att):
            threads.append(threading.get_ident())
        def history(db, att):
            threads.append(threading.get_ident())
            return delivered_history(db, att)
        with patch("partyline.attachment_wiring.fence_workspaces.load", side_effect=fence), \
             patch("partyline.attachment_resume.delivered_history", side_effect=history):
            await resume_adapter("one", None, **self.resume_arguments())
        self.assertEqual(len(threads), 2)
        self.assertTrue(all(ident != main for ident in threads))

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_resume_adapter_loads_write_grants(self, *_mocks):
        await resume_adapter("one", None, **self.resume_arguments())
        self.assertEqual([row["path"] for row in self.captured["write_grants"]], [self.grant])

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_session_resuming_adapter_without_a_session_is_refused(self, *_mocks):
        arguments = self.resume_arguments()
        arguments["adapter_metadata"] = {
            "fake": {"capabilities": {"resume": True, "resume_needs_session": True}}}
        with patch.object(FakeAdapter, "start", new_callable=AsyncMock) as start:
            with self.assertRaises(HTTPException) as caught:
                await resume_adapter("one", None, **arguments)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("@luna never claimed a CLI session", caught.exception.detail)
        self.assertIn("replace it with a fresh process", caught.exception.detail)
        # Refused before the spawn, so nothing could reach Popen.
        start.assert_not_called()
        self.assertNotIn("luna", self.runtime.live)

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_id_resuming_adapter_without_a_session_still_resumes(self, *_mocks):
        # Claude resumes by attachment id and never declares the capability.
        self.assertIsNone(self.db.get_attachment("one")["cli_session"])
        await resume_adapter("one", None, **self.resume_arguments())
        self.assertIn("att", self.captured)

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_resume_keeps_epoch_and_arms_rotation_at_the_safe_point(self, *_mocks):
        from partyline.compaction_rotation import Armed
        self.db._exec(
            "INSERT INTO attachment_context_epochs(attachment_id,epoch) VALUES('one',7)")
        for index in range(2):
            self.db._exec(
                "INSERT INTO compaction_events(attachment_id,runtime_owner,trigger,turn,created_at) "
                "VALUES('one',?,'auto',?,0)", (f"old-{index}", index + 1))
            event_id = self.db._exec(
                "SELECT id FROM compaction_events WHERE attachment_id='one' AND runtime_owner=?",
                (f"old-{index}",)).fetchone()["id"]
            self.db._exec(
                "INSERT INTO compaction_context_events(event_id,attachment_id,epoch) "
                "VALUES(?,'one',7)", (event_id,))
        self.db.set_setting("max_compactions_per_process", "2")
        await resume_adapter("one", None, **self.resume_arguments())
        from partyline.compaction_events import compaction_count
        self.assertEqual(compaction_count(self.db, "one"), 2)
        epoch = self.db._exec(
            "SELECT epoch FROM attachment_context_epochs WHERE attachment_id='one'").fetchone()
        self.assertEqual(epoch["epoch"], 7)
        armed = self.runtime.rotations["one"]
        self.assertIsInstance(armed, Armed)
        self.assertEqual((armed.count, armed.limit), (2, 2))
        self.runtime.reattaching.add("one")
        from partyline.compaction_rotation import blocker
        self.assertEqual(blocker(self.runtime, self.db.get_attachment("one")),
                         "it is being restored")

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_fresh_restart_path_advances_epoch(self, *_mocks):
        from partyline.reattach import ReattachCoordinator, create_restart_plan
        from partyline.contracts import RestartPlanRequest
        metadata = {"raw": {"capabilities": {"listens": False, "resume": False}}}
        self.db._exec("UPDATE attachments SET adapter='raw', status='running' WHERE id='one'")
        self.runtime.live["one"] = object()
        create_restart_plan(self.runtime, metadata,
                            RestartPlanRequest(conversation_id="line", mode="automatic"))
        self.runtime.live.clear()
        self.db._exec("UPDATE attachments SET status='exited' WHERE id='one'")
        arguments = self.resume_arguments()
        arguments["adapter_metadata"] = metadata

        async def restart(ident, pending):
            return await resume_adapter(ident, pending, **arguments)

        await ReattachCoordinator(self.runtime, restart).run_automatic()
        self.assertFalse(self.captured["att"]["resume"])
        epoch = self.db._exec(
            "SELECT epoch FROM attachment_context_epochs WHERE attachment_id='one'").fetchone()
        self.assertEqual(epoch["epoch"], 2)

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    async def test_resume_resumes_into_the_same_temp_directory(self, *_mocks):
        # provision_connection runs for real: it is the seam that re-ensures
        # the attachment's private temp directory (5.12), and its connection
        # file lands beside the sandbox database.
        from pathlib import Path
        from partyline.attachment_tmp import attachment_tmp_dir

        await resume_adapter("one", None, **self.resume_arguments())
        expected = str(attachment_tmp_dir("one"))
        self.assertEqual(self.captured["att"]["tmp_dir"], expected)
        self.assertTrue(Path(expected).is_dir())

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_resumed_process_briefing_receives_saved_global_prose(self, *_mocks):
        prose = "Keep the saved release notes in view."
        self.db.set_setting("global_prose", prose)
        await resume_adapter("one", None, **self.resume_arguments())
        self.assertEqual(self.captured["att"]["global_prose"], prose)
        self.assertIn(prose, self.captured["briefing"])

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_resumed_process_briefing_gets_none_for_empty_global_prose(self, *_mocks):
        self.db.set_setting("global_prose", " \n ")
        await resume_adapter("one", None, **self.resume_arguments())
        self.assertIsNone(self.captured["att"]["global_prose"])
        self.assertNotIn("Keep the saved release notes in view.", self.captured["briefing"])
        self.assertEqual(self.captured["att"]["digest_rider"](), "")

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_resumed_non_emitter_gets_global_prose_once_on_digest_rider(self, *_mocks):
        prose = "Keep repository style guidelines in view."
        self.db.set_setting("global_prose", prose)
        await resume_adapter("one", None, **self.resume_arguments())
        rider = self.captured["att"]["digest_rider"]
        first = rider()
        self.assertIn(prose, first)
        self.assertEqual(rider(), "")

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_resumed_emitter_does_not_get_global_prose_on_digest_rider(self, *_mocks):
        prose = "Keep repository style guidelines in view."
        self.db.set_setting("global_prose", prose)
        self.db.add_attachment(
            "emit", "line", "watcher", "fake", ["fake"], self.directory.name,
            process_traits={"emitter": True},
        )
        self.db._exec("UPDATE attachments SET status='exited' WHERE id='emit'")
        await resume_adapter("emit", None, **self.resume_arguments())
        self.assertEqual(self.captured["att"]["digest_rider"](), "")

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_fresh_spawn_does_not_repeat_global_prose_on_digest_rider(self, *_mocks):
        from partyline.attachment_start import prepare_attachment

        prose = "Keep repository style guidelines in view."
        self.db.set_setting("global_prose", prose)
        att = self.db.get_attachment("one")
        att["runtime_owner"] = "fresh-owner"
        prepare_attachment(att, self.runtime, lambda *_args: "hook", "")
        self.assertEqual(att["global_prose"], prose)
        self.assertEqual(att["digest_rider"](), "")

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_superseded_queued_global_prose_is_dropped_on_resume(self, *_mocks):
        from partyline.global_prose_delivery import push_global_prose
        from partyline.resume_backlog import addressed_backlog

        self.db._exec("UPDATE attachments SET status='starting' WHERE id='one'")
        self.db.set_setting("global_prose", "Obsolete guidance.")
        await push_global_prose(self.runtime, None, "Obsolete guidance.")
        queued = self.db.messages_after("line", 0, "luna", "one")
        self.assertEqual(len(queued), 1)
        await self.db.queue_delivery_ids("one", [queued[0]["id"]], None)

        # Exit before receipt, then clear while inactive.
        self.db._exec("UPDATE attachments SET status='exited' WHERE id='one'")
        self.db.set_setting("global_prose", None)

        self.assertEqual(addressed_backlog(self.runtime, self.db.get_attachment("one")), [])
        await resume_adapter("one", None, **self.resume_arguments())
        self.assertIsNone(self.captured["att"]["global_prose"])
        self.assertEqual(self.captured["att"]["digest_rider"](), "")

        # Replacing with newer prose while inactive also drops the obsolete queued notice
        # and delivers only the current prose once via the resume rider.
        self.runtime.live.clear()
        self.db._exec("UPDATE attachments SET status='exited' WHERE id='one'")
        self.db.set_setting("global_prose", "Current guidance.")
        self.assertEqual(addressed_backlog(self.runtime, self.db.get_attachment("one")), [])
        await resume_adapter("one", None, **self.resume_arguments())
        rider = self.captured["att"]["digest_rider"]
        self.assertIn("Current guidance.", rider())
        self.assertEqual(rider(), "")

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_paused_resume_revalidates_global_prose_before_deferred_paste(self, *_mocks):
        from partyline.global_prose_delivery import push_global_prose
        from partyline.resume_continuation import drain, resume_with_backlog

        self.db._exec("UPDATE attachments SET status='starting' WHERE id='one'")
        self.db.set_setting("global_prose", "Old paused guidance.")
        await push_global_prose(self.runtime, None, "Old paused guidance.")
        self.db._exec("UPDATE attachments SET status='exited' WHERE id='one'")

        ready_gate = asyncio.Event()

        def make(*args, **kwargs):
            adapter = self.make_adapter(*args, **kwargs)
            adapter.stage_startup_delivery = lambda _m: False

            async def start():
                await self.db.set_attachment_status_async(
                    "one", "running", adapter.att["runtime_owner"]
                )

            async def wait_ready():
                await ready_gate.wait()
                return True

            adapter.start = start
            adapter.wait_ready = wait_ready
            return adapter

        async def resume(ident, pending):
            return await resume_adapter(ident, pending, **self.resume_arguments(make))

        resumed = await resume_with_backlog(self.runtime, "one", resume)
        # Clear global_prose while resume is paused waiting for readiness.
        prev = self.db.get_setting("global_prose")
        upd = self.db.set_setting("global_prose", None)
        await push_global_prose(self.runtime, prev, upd)
        self.assertEqual(len(resumed.adapter.deliveries), 1)
        self.assertIn("cleared", resumed.adapter.deliveries[0][0]["body"].lower())

        ready_gate.set()
        await asyncio.wait_for(drain(), 0.5)
        self.assertEqual(len(resumed.adapter.deliveries), 1)
        self.assertNotIn("Old paused guidance.", resumed.adapter.deliveries[0][0]["body"])

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_resume_staging_drops_superseded_global_prose_snapshot(self, *_mocks):
        from partyline.global_prose_delivery import push_global_prose
        from partyline.resume_backlog import addressed_backlog

        self.db._exec("UPDATE attachments SET status='starting' WHERE id='one'")
        self.db.set_setting("global_prose", "Stale staged guidance.")
        await push_global_prose(self.runtime, None, "Stale staged guidance.")
        self.db._exec("UPDATE attachments SET status='exited' WHERE id='one'")

        snapshot = addressed_backlog(self.runtime, self.db.get_attachment("one"))
        self.assertEqual(len(snapshot), 1)

        # Clear after snapshot, before resume_adapter stages startup delivery.
        self.db.set_setting("global_prose", None)
        staged = []

        def make(*args, **kwargs):
            adapter = self.make_adapter(*args, **kwargs)
            adapter.stage_startup_delivery = lambda msgs: (staged.extend(msgs) or bool(msgs))
            return adapter

        resumed = await resume_adapter("one", snapshot, **self.resume_arguments(make))
        self.assertFalse(resumed.startup_delivery_staged)
        self.assertEqual(staged, [])
        self.assertEqual(snapshot, [])

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_clear_during_threaded_staging_discards_stale_prompt_and_flushes_clear(
        self, *_mocks
    ):
        import threading
        from partyline.global_prose_delivery import push_global_prose
        from partyline.resume_continuation import drain, resume_with_backlog

        self.db._exec("UPDATE attachments SET status='starting' WHERE id='one'")
        self.db.set_setting("global_prose", "Old staged guidance.")
        await push_global_prose(self.runtime, None, "Old staged guidance.")
        self.db._exec("UPDATE attachments SET status='exited' WHERE id='one'")

        entered = threading.Event()
        release = threading.Event()
        seen_prompt_at_start = []

        def make(*args, **kwargs):
            adapter = self.make_adapter(*args, **kwargs)
            adapter.resume = True
            adapter._startup_prompt = ""
            adapter._silent_until_wake = True

            def stage(messages):
                if not messages:
                    return False
                entered.set()
                release.wait(timeout=2)
                adapter._startup_prompt = "\n".join(m["body"] for m in messages)
                adapter._silent_until_wake = False
                return True

            async def start():
                seen_prompt_at_start.append(adapter._startup_prompt)
                await self.db.set_attachment_status_async(
                    "one", "running", adapter.att["runtime_owner"]
                )

            adapter.stage_startup_delivery = stage
            adapter.start = start
            return adapter

        async def resume(ident, pending):
            return await resume_adapter(ident, pending, **self.resume_arguments(make))

        task = asyncio.create_task(resume_with_backlog(self.runtime, "one", resume))
        await asyncio.to_thread(entered.wait, 2)
        prev = self.db.get_setting("global_prose")
        upd = self.db.set_setting("global_prose", None)
        await push_global_prose(self.runtime, prev, upd)
        release.set()

        resumed = await asyncio.wait_for(task, 2)
        await asyncio.wait_for(drain(), 1)
        self.assertFalse(resumed.startup_delivery_staged)
        self.assertEqual(seen_prompt_at_start, [""])
        self.assertIsNone(resumed.adapter.att["global_prose"])
        self.assertEqual(len(resumed.adapter.deliveries), 1)
        self.assertIn("cleared", resumed.adapter.deliveries[0][0]["body"].lower())
        self.assertNotIn("Old staged guidance.", resumed.adapter.deliveries[0][0]["body"])
        clear_id = resumed.adapter.deliveries[0][0]["id"]
        self.assertGreaterEqual(self.db.get_attachment("one")["last_seen"], clear_id)

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_clear_during_adapter_start_flushes_after_startup_receipt(self, *_mocks):
        from partyline.global_prose_delivery import push_global_prose
        from partyline.resume_continuation import drain, resume_with_backlog

        self.db.set_setting("global_prose", "Initial guidance.")
        human = self.db.add_message("line", "greg", "human", "@luna check status")
        start_entered = asyncio.Event()
        start_release = asyncio.Event()
        receipt = asyncio.Event()
        staged = []

        def make(*args, **kwargs):
            adapter = self.make_adapter(*args, **kwargs)

            def stage(messages):
                staged.extend(messages)
                return bool(messages)

            async def start():
                start_entered.set()
                await start_release.wait()
                await self.db.set_attachment_status_async(
                    "one", "running", adapter.att["runtime_owner"]
                )

            adapter.stage_startup_delivery = stage
            adapter.start = start
            adapter.wait_startup_delivery_received = receipt.wait
            return adapter

        async def resume(ident, pending):
            return await resume_adapter(ident, pending, **self.resume_arguments(make))

        task = asyncio.create_task(resume_with_backlog(self.runtime, "one", resume))
        await asyncio.wait_for(start_entered.wait(), 1)
        prev = self.db.get_setting("global_prose")
        upd = self.db.set_setting("global_prose", None)
        await push_global_prose(self.runtime, prev, upd)
        start_release.set()

        resumed = await asyncio.wait_for(task, 2)
        self.assertTrue(resumed.startup_delivery_staged)
        self.assertEqual([m["id"] for m in staged], [human["id"]])
        self.assertIsNone(resumed.adapter.att["global_prose"])

        receipt.set()
        await asyncio.wait_for(drain(), 1)
        self.assertEqual(len(resumed.adapter.deliveries), 1)
        clear_msg = resumed.adapter.deliveries[0][0]
        self.assertIn("cleared", clear_msg["body"].lower())
        self.assertGreaterEqual(self.db.get_attachment("one")["last_seen"], clear_msg["id"])

    async def test_clear_during_rendering_preserves_positional_prompt_and_connection_hint(self):
        import threading
        from partyline.adapters.bundled.antigravity.adapter import PartylineAdapter
        from partyline.global_prose_delivery import push_global_prose
        from partyline.resume_continuation import drain, resume_with_backlog

        self.db._exec("UPDATE attachments SET status='starting' WHERE id='one'")
        self.db.set_cli_session("one", "conv-1", None)
        self.db.set_setting("global_prose", "Old render guidance.")
        await push_global_prose(self.runtime, None, "Old render guidance.")
        human = self.db.add_message("line", "greg", "human", "@luna keep working")
        self.db._exec("UPDATE attachments SET status='exited' WHERE id='one'")

        entered = threading.Event()
        release = threading.Event()
        first_call = [True]
        captured_argv = []
        receipt = asyncio.Event()

        def make(_kind, att, post, _on_status, on_cli_session=None):
            status_cb = self.runtime.status_callback(
                att["id"], att["conv_id"], att["runtime_owner"]
            )
            adapter = PartylineAdapter(att, post, status_cb, on_cli_session)
            orig_format = adapter.format_digest

            def paused_format(messages):
                if first_call[0]:
                    first_call[0] = False
                    entered.set()
                    release.wait(timeout=2)
                return orig_format(messages)

            async def stub_start():
                captured_argv.extend(adapter.build_command())
                await self.db.set_attachment_status_async(
                    "one", "running", adapter.att["runtime_owner"]
                )

            adapter.format_digest = paused_format
            adapter.start = stub_start
            adapter.wait_startup_delivery_received = receipt.wait
            return adapter

        async def resume(ident, pending):
            args = self.resume_arguments(make)
            args["adapter_metadata"] = {"fake": {"capabilities": {"resume": True}}}
            return await resume_adapter(ident, pending, **args)

        task = asyncio.create_task(resume_with_backlog(self.runtime, "one", resume))
        await asyncio.to_thread(entered.wait, 2)
        prev = self.db.get_setting("global_prose")
        upd = self.db.set_setting("global_prose", None)
        await push_global_prose(self.runtime, prev, upd)
        release.set()

        resumed = await asyncio.wait_for(task, 2)
        self.assertTrue(resumed.startup_delivery_staged)
        self.assertIn("--prompt-interactive", captured_argv)
        prompt = captured_argv[captured_argv.index("--prompt-interactive") + 1]
        self.assertIn(human["body"], prompt)
        self.assertIn(resumed.adapter.att["agent_command"], prompt)
        self.assertNotIn("Old render guidance.", prompt)
        self.assertIsNone(resumed.adapter.att["global_prose"])

        # Cancel background settle cleanly after confirming receipt path.
        resumed.adapter.deliver = AsyncMock(return_value=None)
        receipt.set()
        await asyncio.wait_for(drain(), 1)
        resumed.adapter.deliver.assert_awaited_once()
        flushed = resumed.adapter.deliver.await_args.args[0]
        self.assertIn("cleared", flushed[0]["body"].lower())

    async def test_clear_during_antigravity_pre_spawn_log_prep_revalidates_launch_command(self):
        import threading
        from partyline.adapters.bundled.antigravity.adapter import PartylineAdapter
        from partyline.global_prose_delivery import push_global_prose
        from partyline.resume_continuation import drain, resume_with_backlog

        self.db._exec("UPDATE attachments SET status='starting' WHERE id='one'")
        self.db.set_cli_session("one", "conv-2", None)
        self.db.set_setting("global_prose", "Old pre-spawn guidance.")
        await push_global_prose(self.runtime, None, "Old pre-spawn guidance.")
        human = self.db.add_message("line", "greg", "human", "@luna ship it")
        self.db._exec("UPDATE attachments SET status='exited' WHERE id='one'")

        prep_entered = threading.Event()
        prep_release = threading.Event()
        spawned_argvs = []
        receipt = asyncio.Event()

        class FakeProc:
            pid = 99999

            def poll(self):
                return None

        def make(_kind, att, post, _on_status, on_cli_session=None):
            status_cb = self.runtime.status_callback(
                att["id"], att["conv_id"], att["runtime_owner"]
            )
            adapter = PartylineAdapter(att, post, status_cb, on_cli_session)

            def paused_log_mark():
                prep_entered.set()
                prep_release.wait(timeout=2)
                adapter._log_mark = (0, 0)

            adapter._remember_log_mark = paused_log_mark
            adapter._drain = AsyncMock()
            adapter._watch_exit = AsyncMock()
            adapter._run = AsyncMock()
            adapter.wait_startup_delivery_received = receipt.wait
            return adapter

        async def resume(ident, pending):
            args = self.resume_arguments(make)
            args["adapter_metadata"] = {"fake": {"capabilities": {"resume": True}}}
            return await resume_adapter(ident, pending, **args)

        import subprocess as _subprocess

        real_popen = _subprocess.Popen

        def fake_popen(argv, **kwargs):
            if argv and argv[0] == "git":
                return real_popen(argv, **kwargs)
            spawned_argvs.append(list(argv))
            return FakeProc()

        with patch("partyline.fence.features.enabled", return_value=False), \
             patch("partyline.process_exit.new_scope", return_value=None), \
             patch("partyline.process_memory.scope_argv", side_effect=lambda argv, *a, **k: argv), \
             patch("partyline.adapters.base.subprocess.Popen", side_effect=fake_popen):
            task = asyncio.create_task(resume_with_backlog(self.runtime, "one", resume))
            await asyncio.to_thread(prep_entered.wait, 2)
            prev = self.db.get_setting("global_prose")
            upd = self.db.set_setting("global_prose", None)
            await push_global_prose(self.runtime, prev, upd)
            prep_release.set()
            resumed = await asyncio.wait_for(task, 2)

        if resumed.adapter.master is not None:
            os.close(resumed.adapter.master)
            resumed.adapter.master = None

        self.assertEqual(len(spawned_argvs), 1)
        argv = spawned_argvs[0]
        self.assertIn("--prompt-interactive", argv)
        prompt = argv[argv.index("--prompt-interactive") + 1]
        self.assertIn(human["body"], prompt)
        self.assertIn(resumed.adapter.att["agent_command"], prompt)
        self.assertNotIn("Old pre-spawn guidance.", prompt)
        self.assertTrue(resumed.startup_delivery_staged)
        self.assertIsNone(resumed.adapter.att["global_prose"])

        resumed.adapter.deliver = AsyncMock(return_value=None)
        receipt.set()
        await asyncio.wait_for(drain(), 1)
        for bg in resumed.adapter._tasks:
            bg.cancel()

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_status_refusal_names_attachment_and_line(self, *_mocks):
        self.db.claim_attachment("one", "live-generation")
        self.db.set_attachment_status("one", "running", "live-generation")
        self.db._exec(
            "UPDATE attachments SET runtime_started_at=? WHERE id='one'", (STARTED_AT,)
        )
        self.runtime.live["one"] = FakeAdapter(att={"runtime_owner": "live-generation"})
        with self.assertRaises(HTTPException) as raised:
            await resume_adapter("one", None, **self.resume_arguments())

        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(
            raised.exception.detail,
            "attachment 'one' (@luna) on line 'Line' is already live; "
            f"nothing to resume (started 2026-09-25 10:14:52 UTC, generation "
            f"{hashlib.sha256(b'live-generation').hexdigest()[:8]})",
        )

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_claim_refusal_refreshes_same_attachment_liveness(self, *_mocks):
        self.db.set_setting("max_live_processes", "4")
        for ident in ("other-a", "other-b", "other-c"):
            self.db.add_attachment(
                ident, "line", ident, "fake", ["fake"], self.directory.name, ident
            )
            self.db.set_attachment_status(ident, "running", ident)

        async def competing_resume(
            db, att_id, runtime_owner, requested_lease, *, grandfathered=False
        ):
            self.assertTrue(self.db.claim_attachment(att_id, "manual-generation"))
            self.assertTrue(
                self.db.set_attachment_status(att_id, "running", "manual-generation")
            )
            self.db._exec(
                "UPDATE attachments SET runtime_started_at=? WHERE id=?",
                (STARTED_AT, att_id),
            )
            self.runtime.live[att_id] = FakeAdapter(
                att={"runtime_owner": "manual-generation"}
            )
            return await claim_resume(
                db, att_id, runtime_owner, requested_lease, grandfathered=grandfathered
            )

        with patch("partyline.attachment_resume.claim_resume", side_effect=competing_resume):
            with self.assertRaises(HTTPException) as raised:
                await resume_adapter("one", None, **self.resume_arguments())

        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(
            raised.exception.detail,
            "attachment 'one' (@luna) on line 'Line' is already live; "
            f"nothing to resume (started 2026-09-25 10:14:52 UTC, generation "
            f"{hashlib.sha256(b'manual-generation').hexdigest()[:8]})",
        )

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_explicit_resume_of_long_stopped_process_is_refused_at_capacity(self, *_mocks):
        self.db.set_setting("max_live_processes", "4")
        for index in range(4):
            ident = f"active-{index}"
            self.db.add_attachment(
                ident, "line", ident, "fake", ["fake"], self.directory.name, ident,
                memory_limit="4G",
            )
            self.db.set_attachment_status(ident, "running", ident)

        with self.assertRaises(HTTPException) as raised:
            await resume_adapter("one", None, **self.resume_arguments())

        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("4 of 4 live processes", raised.exception.detail)
        self.assertEqual(self.db.get_attachment("one")["status"], "exited")

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_restart_plan_member_is_grandfathered_at_capacity(self, *_mocks):
        self.db.set_setting("max_live_processes", "4")
        self.runtime.reattaching.add("one")
        for index in range(4):
            ident = f"active-{index}"
            self.db.add_attachment(
                ident, "line", ident, "fake", ["fake"], self.directory.name, ident,
                memory_limit="4G",
            )
            self.db.set_attachment_status(ident, "running", ident)

        await resume_adapter("one", None, **self.resume_arguments())

        self.assertEqual(self.db.get_attachment("one")["status"], "starting")
        self.assertIn("one", self.runtime.live)

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_claim_refusal_identifies_a_different_live_attachment(self, *_mocks):
        async def competing_handle(
            db, att_id, runtime_owner, requested_lease, *, grandfathered=False
        ):
            self.db.add_attachment(
                "other", "line", "luna", "fake", ["fake"], self.directory.name
            )
            self.db.set_attachment_status("other", "exited", None)
            self.assertTrue(self.db.claim_attachment("other", "other-generation"))
            self.assertTrue(
                self.db.set_attachment_status("other", "running", "other-generation")
            )
            self.db._exec(
                "UPDATE attachments SET runtime_started_at=? WHERE id='other'",
                (STARTED_AT,),
            )
            self.runtime.live["other"] = FakeAdapter(
                att={"runtime_owner": "other-generation"}
            )
            return await claim_resume(
                db, att_id, runtime_owner, requested_lease, grandfathered=grandfathered
            )

        with patch("partyline.attachment_resume.claim_resume", side_effect=competing_handle):
            with self.assertRaises(HTTPException) as raised:
                await resume_adapter("one", None, **self.resume_arguments())

        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(
            raised.exception.detail,
            "cannot resume attachment 'one' (@luna) on line 'Line': handle is already "
            "live as attachment 'other' (@luna) on line 'Line' "
            f"(started 2026-09-25 10:14:52 UTC, generation "
            f"{hashlib.sha256(b'other-generation').hexdigest()[:8]})",
        )

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    @patch("partyline.attachment_wiring.provision_connection")
    async def test_concurrent_resumes_only_start_one_attachment(self, *_mocks):
        started = asyncio.Event()
        release = asyncio.Event()
        made = []

        class BlockingAdapter(FakeAdapter):
            async def start(self):
                started.set()
                await release.wait()

        def make_adapter(_adapter, att, *_args, **_kwargs):
            adapter = BlockingAdapter(att=att)
            made.append(adapter)
            return adapter

        arguments = self.resume_arguments(make_adapter)
        first = asyncio.create_task(resume_adapter("one", None, **arguments))
        await started.wait()
        second = asyncio.create_task(resume_adapter("one", None, **arguments))
        await asyncio.sleep(0)
        self.assertEqual(len(made), 1)
        release.set()
        resumed = await first
        with self.assertRaises(HTTPException) as raised:
            await second

        self.assertEqual(len(made), 1)
        self.assertEqual(resumed.adapter, made[0])
        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("already live", raised.exception.detail)
        self.assertIn("one", raised.exception.detail)

    @patch("partyline.attachment_wiring.bind_role_delivery")
    @patch("partyline.attachment_wiring.bind_connection_hint")
    async def test_cleanup_during_resume_provisioning_keeps_connection_and_mcp_files(self, *_mocks):
        from pathlib import Path
        from partyline.agent_connection import provision_connection
        from partyline.storage_cleanup import cleanup

        observed = []

        def provision(db_path, att):
            observed.append(self.db.get_attachment(att['id'])['status'])
            provision_connection(db_path, att)
            cleanup(self.db, attachment_id=att['id'])
            for suffix in ('.json', '.mcp.json'):
                self.assertTrue(Path(db_path + '.agent-connections', att['id'] + suffix).is_file())

        with patch('partyline.attachment_wiring.provision_connection', side_effect=provision):
            await resume_adapter('one', None, **self.resume_arguments())
        self.assertEqual(observed, ['starting'])

    @patch("partyline.attachment_wiring.provision_connection", side_effect=OSError('disk full'))
    async def test_resume_preparation_failure_releases_the_starting_claim(self, _provision):
        with self.assertRaises(HTTPException) as raised:
            await resume_adapter('one', None, **self.resume_arguments())
        self.assertEqual(raised.exception.status_code, 500)
        self.assertEqual(self.db.get_attachment('one')['status'], 'exited')
