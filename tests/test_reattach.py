import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime
import hashlib
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from partyline.auth_guard import Principal
from partyline.conversation_routes import unique_handle
from partyline.db import Db
from partyline.reattach import (
    ContinuationDeliveryPending,
    ReattachCoordinator,
    ResumedAttachment,
)
from partyline.reattach import create_restart_plan
from partyline.contracts import RestartPlanRequest
from partyline.restart_lease import RestartPlanLeaseLost
from partyline.resource_budget import GIB, Host, claim_resume, reserve_new_attachment
from partyline.resource_routes import register_resource_routes
from partyline.runtime import ChatRuntime


class ReadyAdapter:
    def __init__(self, order, name, *, ready=True, startup_received=True):
        self.order = order
        self.name = name
        self.ready = ready
        self.startup_received = startup_received
        self.deliveries = []
        self.stopped = False
        self.att = {"runtime_owner": None}

    async def deliver(self, messages):
        self.deliveries.append(messages)
        self.order.append(f"deliver:{self.name}")

    async def wait_ready(self):
        self.order.append(f"ready:{self.name}")
        return self.ready

    async def wait_startup_delivery_received(self):
        self.order.append(f"receipt:{self.name}")
        return self.startup_received

    async def stop(self):
        self.stopped = True


class FailingDeliveryAdapter(ReadyAdapter):
    async def deliver(self, messages):
        self.deliveries.append(messages)
        self.order.append(f"deliver:{self.name}")
        raise RuntimeError("input was not accepted")


class ReplacingDeliveryAdapter(ReadyAdapter):
    def __init__(self, order, name, replacement, attachment_id):
        super().__init__(order, name)
        self.replacement = replacement
        self.attachment_id = attachment_id
        self.lock_attempted = threading.Event()
        self.replacement_finished = threading.Event()
        self.replacement_crossed_before_write = False
        self.replacement_task = None

    def replace(self):
        original_guard = self.replacement._runtime_serialized

        @contextmanager
        def signalled_guard():
            self.lock_attempted.set()
            with original_guard():
                yield

        self.replacement._runtime_serialized = signalled_guard
        self.replacement.mark_stale_attachments()
        self.replacement.claim_attachment(self.attachment_id, "new-generation")
        self.replacement.set_attachment_status(
            self.attachment_id, "running", "new-generation"
        )
        self.replacement_finished.set()

    async def deliver(self, messages):
        self.replacement_task = asyncio.create_task(asyncio.to_thread(self.replace))
        await asyncio.to_thread(self.lock_attempted.wait)
        try:
            await asyncio.wait_for(
                # Actual lock-wait bound: 40 ms stays below the 50 ms budget.
                asyncio.to_thread(self.replacement_finished.wait), timeout=0.04
            )
        except TimeoutError:
            pass
        self.replacement_crossed_before_write = self.replacement_finished.is_set()
        await super().deliver(messages)


class ReattachCoordinatorTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = Db(f"{self.directory.name}/partyline.db")
        self.db.create_conversation("line", "Line")
        self.runtime = ChatRuntime(self.db)
        self.order = []
        for ident, name in (("one", "sol"), ("two", "terra")):
            self.db.add_attachment(ident, "line", name, "fake", ["fake"], self.directory.name)
            self.db.set_attachment_status(ident, "exited", None)
        self.plan = self.db.save_restart_plan(
            "line", ["one", "two"], "Continue the TypeScript review."
        )

    async def asyncTearDown(self):
        self.db.close()
        self.directory.cleanup()

    async def _run_with_backlogs(self, plan=None):
        pending_by_name = {}

        async def resume(attachment_id, pending):
            attachment = self.db.get_attachment(attachment_id)
            name = attachment["name"]
            pending_by_name[name] = pending
            adapter = ReadyAdapter(self.order, name)
            adapter.att["runtime_owner"] = attachment["runtime_owner"]
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        await ReattachCoordinator(self.runtime, resume).run(plan or self.plan, "greg")
        return pending_by_name

    async def test_each_process_is_delivered_and_ready_before_the_next_starts(self):
        adapters = {}

        async def resume(attachment_id, _pending):
            name = self.db.get_attachment(attachment_id)["name"]
            self.order.append(f"start:{name}")
            adapter = ReadyAdapter(self.order, name)
            adapters[attachment_id] = adapter
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        result = await ReattachCoordinator(self.runtime, resume).run(self.plan, "greg")

        self.assertEqual(
            self.order,
            [
                "start:sol",
                "ready:sol",
                "deliver:sol",
                "start:terra",
                "ready:terra",
                "deliver:terra",
            ],
        )
        self.assertEqual(result.ready, ("sol", "terra"))
        self.assertIn("Continuation debrief", adapters["one"].deliveries[0][0]["body"])

    async def test_rotation_waits_for_the_whole_manual_reattach_plan(self):
        from partyline.compaction_events import compaction_count
        from partyline.compaction_rotation import arm, turn_ended

        self.db.set_setting("max_compactions_per_process", "2")
        self.db._exec(
            "INSERT INTO attachment_context_epochs(attachment_id,epoch) VALUES('one',7)")
        for index in range(2):
            self.db._exec(
                "INSERT INTO compaction_events(attachment_id,runtime_owner,trigger,turn,created_at) "
                "VALUES('one',?,'auto',?,0)", (f"before-{index}", index + 1))
            event_id = self.db._exec(
                "SELECT id FROM compaction_events WHERE attachment_id='one' AND runtime_owner=?",
                (f"before-{index}",)).fetchone()["id"]
            self.db._exec(
                "INSERT INTO compaction_context_events(event_id,attachment_id,epoch) "
                "VALUES(?,'one',7)", (event_id,))
        self.plan = self.db.save_restart_plan("line", ["one", "two"], "", mode="offer")
        during_plan = []
        resumed = []

        async def resume(attachment_id, _pending):
            resumed.append(attachment_id)
            owner = f"resumed-{attachment_id}"
            self.db._exec(
                "UPDATE attachments SET status='running',runtime_owner=? WHERE id=?",
                (owner, attachment_id))
            att = self.db.get_attachment(attachment_id)
            adapter = ReadyAdapter(self.order, att["name"])
            adapter.att["runtime_owner"] = owner
            self.runtime.live[attachment_id] = adapter
            if attachment_id == "one":
                count = compaction_count(self.db, attachment_id)
                arm(self.runtime, att, f"{count} compactions, limit 2", count, 2)
            if attachment_id == "two":
                during_plan.append(await turn_ended(
                    self.runtime, None, "one", "resumed-one"))
                self.assertIsNone(self.runtime.rotations["one"].asked_id)
            return ResumedAttachment(adapter, False)

        coordinator = ReattachCoordinator(self.runtime, resume)
        await coordinator.choose(
            "line", {"type": "reattach", "token": self.plan["token"], "action": "accept"}, "greg"
        )

        self.assertEqual(resumed, ["one", "two"])
        self.assertEqual(during_plan, [False])
        self.assertEqual(self.runtime.restart_plan_order, [])
        self.assertNotIn("one", self.runtime.reattaching)
        self.assertFalse(await turn_ended(self.runtime, None, "one", "resumed-one"))
        asks = [message for message in self.db.list_messages("line")
                if message.get("audience_attachment_id") == "one"
                and "hand-off note" in message["body"]]
        self.assertEqual(len(asks), 1)

    async def test_restart_plan_grandfathers_over_budget_fleet_and_refuses_new_starts(self):
        max_live = 8
        self.db.set_setting("max_live_processes", str(max_live))
        self.db.set_setting("memory_reserve_bytes", str(7 * GIB))
        self.db.set_setting("default_process_memory_bytes", str(4 * GIB))
        ids = []
        for index in range(14):
            ident = f"fleet-{index:02d}"
            ids.append(ident)
            self.db.add_attachment(
                ident, "line", f"worker-{index:02d}", "fake", ["fake"],
                self.directory.name, ident, memory_limit="4G",
            )
            self.db.set_attachment_status(ident, "running", ident)
        self.db.save_restart_plan("line", ids, "resume all", mode="automatic")

        async def resume(attachment_id, _pending):
            owner = f"new-{attachment_id}"
            attachment = self.db.get_attachment(attachment_id)
            admitted = await claim_resume(
                self.db, attachment_id, owner, 4 * GIB,
                grandfathered=attachment_id in self.runtime.reattaching,
            )
            self.assertTrue(admitted, attachment_id)
            adapter = ReadyAdapter(self.order, attachment["name"])
            adapter.att["runtime_owner"] = owner
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        app = FastAPI()

        @app.middleware("http")
        async def identify(request, call_next):
            request.state.principal = Principal(kind="user", name="operator")
            return await call_next(request)

        register_resource_routes(app, self.runtime)
        host = Host(cpus=10, ram_bytes=8 * GIB)
        with patch("partyline.resource_budget.host_resources", return_value=host):
            result = await ReattachCoordinator(self.runtime, resume).run_automatic()
            self.assertIsNotNone(result)
            self.assertEqual(len(result.ready), 14)
            view = TestClient(app).get("/api/resources").json()
            self.assertEqual(view["live_processes"], 14)
            self.assertEqual(view["max_live_processes"], 8)
            self.assertEqual(view["memory_reserved_bytes"], 14 * GIB)
            self.assertEqual(view["memory_cap_bytes"], 56 * GIB)
            self.assertEqual(view["memory_budget_bytes"], GIB)

            with self.assertRaises(HTTPException) as first_refusal:
                await reserve_new_attachment(
                    self.db, att_id="new-one", conv_id="line", name="new-one",
                    adapter="fake", command=["fake"], cwd=self.directory.name,
                    runtime_owner="new-one",
                )
            self.assertEqual(first_refusal.exception.status_code, 409)
            self.assertIn("14 of 8 live processes", first_refusal.exception.detail)
            self.assertIsNone(self.db.get_attachment("new-one"))

            for ident in ids[:2]:
                owner = self.runtime.live[ident].att["runtime_owner"]
                await self.db.set_attachment_status_async(ident, "exited", owner)
                self.runtime.live.pop(ident)
            with self.assertRaises(HTTPException) as second_refusal:
                await reserve_new_attachment(
                    self.db, att_id="new-two", conv_id="line", name="new-two",
                    adapter="fake", command=["fake"], cwd=self.directory.name,
                    runtime_owner="new-two",
                )
            self.assertEqual(second_refusal.exception.status_code, 409)
            self.assertIn("12 of 8 live processes", second_refusal.exception.detail)

    async def test_reattach_offer_grandfathers_plan_members(self):
        self.db.set_setting("max_live_processes", "4")
        self.db.set_setting("memory_reserve_bytes", str(7 * GIB))
        self.db.set_setting("default_process_memory_bytes", str(4 * GIB))
        for ident in ("one", "two"):
            self.db._exec("UPDATE attachments SET memory_limit='4G' WHERE id=?", (ident,))
            self.db.set_attachment_status(ident, "running", None)

        async def resume(attachment_id, _pending):
            self.assertIn(attachment_id, self.runtime.reattaching)
            attachment = self.db.get_attachment(attachment_id)
            owner = f"offer-{attachment_id}"
            self.assertTrue(await claim_resume(
                self.db, attachment_id, owner, 4 * GIB,
                grandfathered=attachment_id in self.runtime.reattaching,
            ))
            adapter = ReadyAdapter(self.order, attachment["name"])
            adapter.att["runtime_owner"] = owner
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        host = Host(cpus=10, ram_bytes=8 * GIB)
        with patch("partyline.resource_budget.host_resources", return_value=host):
            coordinator = ReattachCoordinator(self.runtime, resume)
            await coordinator.choose(
                "line", {"token": self.plan["token"], "action": "accept"}, "operator"
            )
        self.assertEqual(self.db.get_attachment("one")["status"], "running")
        self.assertEqual(self.db.get_attachment("two")["status"], "running")

    async def test_restart_resume_filters_sibling_speech_when_alpha_speaks_last(self):
        self.db.add_message("line", "terra", "agent", "terra says hello")
        self.db.add_message("line", "sol", "agent", "sol speaks last")

        backlogs = await self._run_with_backlogs()

        self.assertFalse(any(m["sender"] == "terra" for m in backlogs["sol"]))
        self.assertFalse(any(m["sender"] == "sol" for m in backlogs["terra"]))
        self.assertTrue(any("Continuation debrief" in m["body"] for m in backlogs["sol"]))
        self.assertTrue(any("Continuation debrief" in m["body"] for m in backlogs["terra"]))

    async def test_restart_resume_filters_sibling_speech_when_beta_speaks_last(self):
        self.db.add_message("line", "sol", "agent", "sol says hello")
        self.db.add_message("line", "terra", "agent", "terra speaks last")

        backlogs = await self._run_with_backlogs()

        self.assertFalse(any(m["sender"] == "terra" for m in backlogs["sol"]))
        self.assertFalse(any(m["sender"] == "sol" for m in backlogs["terra"]))

    async def test_empty_manual_debrief_does_not_wake_finished_siblings(self):
        empty_debrief_plan = {**self.plan, "debrief": "  "}

        backlogs = await self._run_with_backlogs(empty_debrief_plan)

        self.assertEqual(backlogs, {"sol": [], "terra": []})

    async def test_restart_resume_notice_is_private_to_the_process_cut_mid_turn(self):
        empty_debrief_plan = {**self.plan, "debrief": ""}
        self.db._exec("UPDATE attachments SET turn_open=1 WHERE id='one'")
        self.db.add_message("line", "terra", "agent", "hello")

        backlogs = await self._run_with_backlogs(empty_debrief_plan)

        self.assertTrue(any("after the dogfood restart" in m["body"] for m in backlogs["sol"]))
        self.assertTrue(any("restarted in the middle of a turn" in m["body"]
                            for m in backlogs["sol"]))
        self.assertFalse(any(m["body"] == "hello" for m in backlogs["sol"]))
        self.assertFalse(any("restarted in the middle of a turn" in m["body"]
                             for m in backlogs["terra"]))
        self.assertEqual(backlogs["terra"], [])
        self.assertFalse(any(m["body"] == "hello" for m in backlogs["terra"]))

    async def test_explicit_debrief_reaches_siblings_on_the_plan_line(self):
        plan = {**self.plan, "debrief": "Continue the line's review."}

        backlogs = await self._run_with_backlogs(plan)

        for name in ("sol", "terra"):
            self.assertTrue(any(
                "Continuation debrief: Continue the line's review." in m["body"]
                for m in backlogs[name]
            ))

    async def test_fleet_debrief_does_not_wake_finished_processes_on_other_lines(self):
        self.db.create_conversation("other", "Other")
        self.db.add_attachment("three", "other", "mira", "fake", ["fake"], self.directory.name)
        self.db.set_attachment_status("three", "exited", None)
        plan = {
            **self.plan,
            "attachment_ids": ["one", "two", "three"],
            "debrief": "Continue the requesting line's work.",
        }

        backlogs = await self._run_with_backlogs(plan)

        for name in ("sol", "terra"):
            self.assertTrue(any("Continuation debrief:" in m["body"]
                                for m in backlogs[name]))
        self.assertEqual(backlogs["mira"], [])

    async def test_restart_resume_sibling_hellos_are_not_delivered_as_wakes(self):
        self.db.add_message("line", "sol", "agent", "hello")
        self.db.add_message("line", "terra", "agent", "hello")

        backlogs = await self._run_with_backlogs()

        self.assertFalse(any(m["body"] == "hello" for m in backlogs["sol"]))
        self.assertFalse(any(m["body"] == "hello" for m in backlogs["terra"]))

    async def test_restart_resume_keeps_addressed_mail_and_the_forced_worker_pack(self):
        private = self.db.add_message("line", "system", "system", "private note")
        self.db._exec(
            "UPDATE messages SET audience_attachment_id='one' WHERE id=?", (private["id"],)
        )
        self.db.add_message("line", "greg", "human", "@sol please continue")
        self.db.add_message("line", "greg", "human", "@all read this")
        self.db.add_message(
            "line", "system", "system",
            "☏ workers @sol: captain is assigned; wait for your captain",
        )

        backlogs = await self._run_with_backlogs()
        sol_bodies = [m["body"] for m in backlogs["sol"]]
        terra_bodies = [m["body"] for m in backlogs["terra"]]

        self.assertIn("private note", sol_bodies)
        self.assertIn("@sol please continue", sol_bodies)
        self.assertIn("@all read this", sol_bodies)
        self.assertTrue(any(body.startswith("☏ workers @sol:") for body in sol_bodies))
        self.assertNotIn("private note", terra_bodies)
        self.assertNotIn("@sol please continue", terra_bodies)
        self.assertIn("@all read this", terra_bodies)

    async def test_restart_resume_keeps_plain_person_message_for_a_solo_attachment(self):
        self.db.create_conversation("solo", "Solo")
        self.db.add_attachment("solo", "solo", "solo", "fake", ["fake"], self.directory.name)
        self.db.set_attachment_status("solo", "exited", None)
        plan = self.db.save_restart_plan("solo", ["solo"], "Continue alone.")
        message = self.db.add_message("solo", "greg", "human", "please inspect the result")
        self.db.set_last_seen("solo", message["id"], None)

        backlogs = await self._run_with_backlogs(plan)

        self.assertIn("please inspect the result", [m["body"] for m in backlogs["solo"]])

    async def test_attachment_already_live_before_its_turn_is_ready_without_resume(self):
        self.db.claim_attachment("one", "skip-generation")
        self.db.set_attachment_status("one", "running", "skip-generation")
        started_at = datetime(2026, 9, 25, 10, 14, 52, tzinfo=UTC).timestamp()
        self.db._exec(
            "UPDATE attachments SET runtime_started_at=? WHERE id='one'", (started_at,)
        )
        adapter = ReadyAdapter(self.order, "sol")
        adapter.att["runtime_owner"] = "skip-generation"
        self.runtime.live["one"] = adapter
        resumed = []

        async def resume(*_args):
            resumed.append(True)
            raise AssertionError("already-live attachments must be skipped")

        result = await ReattachCoordinator(self.runtime, resume).run(
            {**self.plan, "attachment_ids": ["one"]}, None
        )

        self.assertEqual(result.ready, ("sol",))
        self.assertEqual(resumed, [])
        body = self.db.list_messages("line")[-2]["body"]
        self.assertEqual(
            body,
            "☏ @sol is already live on line 'Line'; treating it as ready and skipping "
            f"resume (started 2026-09-25 10:14:52 UTC, generation "
            f"{hashlib.sha256(b'skip-generation').hexdigest()[:8]})",
        )

    async def test_live_winner_after_initial_check_is_rechecked_as_ready(self):
        async def manual_resume_wins(attachment_id, _pending):
            adapter = ReadyAdapter(self.order, "sol")
            self.runtime.live[attachment_id] = adapter
            self.db.set_attachment_status(attachment_id, "running", None)
            raise HTTPException(409, "attachment 'sol' (one) on line 'Line' is already live")

        result = await ReattachCoordinator(self.runtime, manual_resume_wins).run(
            {**self.plan, "attachment_ids": ["one"]}, None
        )

        self.assertEqual(result.ready, ("sol",))
        self.assertEqual(result.failed, ())
        bodies = [message["body"] for message in self.db.list_messages("line")]
        self.assertTrue(any("already live" in body and "skipping resume" in body for body in bodies))
        self.assertFalse(any("could not reattach safely" in body for body in bodies))

    async def test_different_attachment_conflict_remains_a_failure(self):
        async def conflicting_resume(_attachment_id, _pending):
            raise HTTPException(409, "'sol' is already attached on 'Other line'")

        result = await ReattachCoordinator(self.runtime, conflicting_resume).run(
            {**self.plan, "attachment_ids": ["one"]}, None
        )

        self.assertEqual(result.ready, ())
        self.assertEqual(result.failed, ("sol",))
        self.assertNotIn("one", self.runtime.live)

    async def test_staged_delivery_advances_cursor_without_pty_delivery(self):
        adapters = {}
        staged = []

        async def resume(attachment_id, pending):
            name = self.db.get_attachment(attachment_id)["name"]
            staged.append(pending)
            adapter = ReadyAdapter(self.order, name)
            adapters[attachment_id] = adapter
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, True)

        result = await ReattachCoordinator(self.runtime, resume).run(self.plan, "greg")

        self.assertEqual(result.ready, ("sol", "terra"))
        self.assertTrue(staged[0])
        self.assertEqual(adapters["one"].deliveries, [])
        self.assertIn("receipt:sol", self.order)
        self.assertEqual(
            self.db.get_attachment("one")["last_seen"], staged[0][-1]["id"]
        )

    async def test_reattach_stages_queued_mail_before_newer_briefing(self):
        old = self.db.add_message("line", "greg", "human", "@sol older")
        self.db.set_last_seen("one", old["id"], None)
        await self.db.queue_delivery_ids("one", [old["id"]], None)
        new = self.db.add_message("line", "greg", "human", "@sol newer")
        staged = []

        async def resume(attachment_id, pending):
            staged.extend(pending)
            adapter = ReadyAdapter(self.order, "sol")
            self.runtime._record_unproved(self.db.get_attachment(attachment_id), adapter, pending)
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, True)

        result = await ReattachCoordinator(self.runtime, resume).run(
            {**self.plan, "attachment_ids": ["one"]}, "greg"
        )
        self.assertEqual(result.ready, ("sol",))
        self.assertLess([m["id"] for m in staged].index(old["id"]),
                        [m["id"] for m in staged].index(new["id"]))
        self.assertEqual(self.db.queued_delivery_ids("one"), [])

    async def test_late_reattach_receipt_credits_staged_and_newer_mail(self):
        from partyline.continuation_delivery import _CONTINUATIONS
        old = self.db.add_message("line", "greg", "human", "@sol older")
        receipt = asyncio.Event()
        started = set(_CONTINUATIONS)
        async def resume(ident, pending):
            adapter = ReadyAdapter(self.order, "sol")
            adapter.wait_startup_delivery_received = receipt.wait
            self.runtime._record_unproved(self.db.get_attachment(ident), adapter, pending)
            self.db.set_attachment_status(ident, "running", None)
            self.runtime.live[ident] = adapter
            return ResumedAttachment(adapter, True)
        result = await ReattachCoordinator(self.runtime, resume, ready_timeout=0).run(
            {**self.plan, "attachment_ids": ["one"]}, "greg"
        )
        self.assertEqual(result.unconfirmed, ("sol",))
        self.assertIn("one", self.runtime.reattaching)
        self.assertIn("one", self.runtime.unconfirmed_reattaching)
        waiters = set(_CONTINUATIONS) - started
        self.assertEqual(len(waiters), 1)
        new = self.db.add_message("line", "greg", "human", "@sol newer")
        await self.runtime.deliver_pending("line", self.db.get_attachment("one"), self.runtime.live["one"])
        self.assertLess(self.db.get_attachment("one")["last_seen"], old["id"])
        receipt.set()
        await asyncio.wait_for(asyncio.gather(*waiters), .5)
        self.assertEqual(self.db.get_attachment("one")["last_seen"], new["id"])
        self.assertNotIn("one", self.runtime.uncredited)
        self.assertNotIn("one", self.runtime.reattaching)
        self.assertNotIn("one", self.runtime.unconfirmed_reattaching)

    async def test_reattach_continues_unstaged_delivery_after_ready_timeout(self):
        from partyline.continuation_delivery import _CONTINUATIONS
        message = self.db.add_message("line", "greg", "human", "@sol older")
        ready = asyncio.Event()
        started = set(_CONTINUATIONS)
        adapter = ReadyAdapter(self.order, "sol")
        adapter.wait_ready = ready.wait
        async def resume(ident, pending):
            self.runtime._record_unproved(self.db.get_attachment(ident), adapter, pending)
            self.db.set_attachment_status(ident, "running", None)
            self.runtime.live[ident] = adapter
            return ResumedAttachment(adapter, False)
        result = await ReattachCoordinator(self.runtime, resume, ready_timeout=0).run(
            {**self.plan, "attachment_ids": ["one"]}, "greg"
        )
        self.assertEqual(result.unconfirmed, ("sol",))
        self.assertIn("one", self.runtime.reattaching)
        self.assertIn("one", self.runtime.unconfirmed_reattaching)
        waiters = set(_CONTINUATIONS) - started
        self.assertEqual(len(waiters), 1)
        self.assertEqual(adapter.deliveries, [])
        ready.set()
        await asyncio.wait_for(asyncio.gather(*waiters), .5)
        self.assertIn(message["id"], [m["id"] for m in adapter.deliveries[0]])
        self.assertGreaterEqual(self.db.get_attachment("one")["last_seen"], message["id"])
        self.assertNotIn("one", self.runtime.reattaching)
        self.assertNotIn("one", self.runtime.unconfirmed_reattaching)

    async def test_late_confirmation_cannot_unblock_a_replacement_activation(self):
        from partyline import continuation_delivery

        for staged, ident in ((True, "one"), (False, "two")):
            with self.subTest(staged=staged):
                att = self.db.get_attachment(ident)
                message = self.db.add_message("line", "greg", "human", f"@{att['name']} continue")
                old = ReadyAdapter(self.order, att["name"])
                old.att["runtime_owner"] = "old"
                self.runtime.live[ident] = old
                self.assertTrue(self.db.claim_attachment(ident, "old"))
                self.runtime.reattaching.add(ident)
                self.runtime.unconfirmed_reattaching.add(ident)

                async def confirm_and_replace(*_args, ident=ident, mid=message["id"], name=att["name"]):
                    # Ownership changed after delivery credit, before block cleanup.
                    self.assertTrue(self.db.set_last_seen(ident, mid, "old"))
                    self.assertTrue(self.db.set_attachment_status(ident, "exited", "old"))
                    self.assertTrue(self.db.claim_attachment(ident, "new"))
                    self.runtime.live[ident] = ReadyAdapter(self.order, name)
                    self.runtime.live[ident].att["runtime_owner"] = "new"
                    return True

                if staged:
                    with patch.object(self.runtime, "confirm_delivery_ids", new=confirm_and_replace):
                        self.assertTrue(await continuation_delivery.staged_receipt(
                            self.runtime, old, ident, [message]
                        ))
                else:
                    with patch.object(continuation_delivery, "deliver_continuation", new=confirm_and_replace):
                        self.assertTrue(await continuation_delivery.continuation_after_ready(
                            self.runtime, old, ident, [message], 90
                        ))
                self.assertIn(ident, self.runtime.reattaching)
                self.assertIn(ident, self.runtime.unconfirmed_reattaching)

    async def test_staged_process_exiting_before_receipt_keeps_cursor(self):
        plan = {**self.plan, "attachment_ids": ["one"]}

        async def resume(attachment_id, _pending):
            adapter = ReadyAdapter(self.order, "sol", startup_received=False)
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, True)

        result = await ReattachCoordinator(self.runtime, resume).run(plan, "greg")

        self.assertEqual(result.failed, ("sol",))
        self.assertEqual(self.db.get_attachment("one")["last_seen"], 0)
        self.assertNotIn("one", self.runtime.live)

    async def test_unstaged_delivery_waits_for_evidence_outside_the_owner_lock(self):
        plan = {**self.plan, "attachment_ids": ["one"]}
        adapter = ReadyAdapter(self.order, "sol")

        async def deliver(messages):
            adapter.deliveries.append(messages)
            return False

        async def wait_delivery_received(message_ids):
            async with self.db.reserve_attachment_delivery("one", None) as reserved:
                self.assertTrue(reserved)
                self.assertTrue(self.db.set_last_seen("one", max(message_ids), None))
            return True

        adapter.deliver = deliver
        adapter.wait_delivery_received = wait_delivery_received

        async def resume(attachment_id, _pending):
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        result = await ReattachCoordinator(self.runtime, resume).run(plan, "greg")

        self.assertEqual(result.ready, ("sol",))
        self.assertEqual(
            self.db.get_attachment("one")["last_seen"], adapter.deliveries[0][-1]["id"]
        )

    async def test_delivery_failure_leaves_cursor_for_recovery(self):
        adapters = {}

        async def resume(attachment_id, _pending):
            name = self.db.get_attachment(attachment_id)["name"]
            adapter = FailingDeliveryAdapter(self.order, name)
            adapters[attachment_id] = adapter
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        result = await ReattachCoordinator(self.runtime, resume).run(self.plan, "greg")

        self.assertEqual(result.failed, ("sol", "terra"))
        self.assertEqual(self.db.get_attachment("one")["last_seen"], 0)
        self.assertEqual(self.db.get_attachment("two")["last_seen"], 0)
        self.assertEqual(len(adapters["one"].deliveries), 1)

    async def test_replacement_claim_blocks_fallback_delivery_to_stale_process(self):
        self.plan["attachment_ids"] = ["one"]
        adapter = ReadyAdapter(self.order, "sol")
        adapter.att["runtime_owner"] = "old-generation"

        async def ready_after_replacement():
            self.assertTrue(
                self.db.set_attachment_status("one", "exited", "old-generation")
            )
            self.assertTrue(self.db.claim_attachment("one", "new-generation"))
            self.assertTrue(
                self.db.set_attachment_status("one", "running", "new-generation")
            )
            return True

        adapter.wait_ready = ready_after_replacement

        async def resume(attachment_id, _pending):
            self.assertTrue(
                self.db.claim_attachment(attachment_id, "old-generation")
            )
            self.assertTrue(
                self.db.set_attachment_status(
                    attachment_id, "running", "old-generation"
                )
            )
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        result = await ReattachCoordinator(self.runtime, resume).run(
            self.plan, "greg"
        )

        self.assertEqual(result.failed, ("sol",))
        self.assertEqual(adapter.deliveries, [])
        self.assertTrue(adapter.stopped)
        self.assertEqual(self.db.get_attachment("one")["status"], "running")
        self.assertEqual(self.db.get_attachment("one")["runtime_owner"], "new-generation")
        self.assertEqual(self.db.get_attachment("one")["last_seen"], 0)

    async def test_replacement_waits_for_fallback_pty_delivery_reservation(self):
        self.plan["attachment_ids"] = ["one"]
        replacement = Db(f"{self.directory.name}/partyline.db")
        adapter = ReplacingDeliveryAdapter(
            self.order, "sol", replacement, "one"
        )
        adapter.att["runtime_owner"] = "old-generation"

        async def resume(attachment_id, _pending):
            self.assertTrue(
                self.db.claim_attachment(attachment_id, "old-generation")
            )
            self.assertTrue(
                self.db.set_attachment_status(
                    attachment_id, "running", "old-generation"
                )
            )
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        try:
            result = await ReattachCoordinator(self.runtime, resume).run(
                self.plan, "greg"
            )
            await adapter.replacement_task
            self.assertEqual(result.ready, ("sol",))
            self.assertFalse(adapter.replacement_crossed_before_write)
            self.assertEqual(len(adapter.deliveries), 1)
            current = replacement.get_attachment("one")
            self.assertEqual(current["runtime_owner"], "new-generation")
            self.assertEqual(current["status"], "running")
        finally:
            replacement.close()

    async def test_an_unready_process_is_stopped_before_the_sequence_advances(self):
        adapters = {}

        async def resume(attachment_id, _pending):
            name = self.db.get_attachment(attachment_id)["name"]
            self.order.append(f"start:{name}")
            adapter = ReadyAdapter(self.order, name, ready=attachment_id != "one")
            adapters[attachment_id] = adapter
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        result = await ReattachCoordinator(self.runtime, resume).run(self.plan, "greg")

        self.assertTrue(adapters["one"].stopped)
        self.assertNotIn("one", self.runtime.live)
        self.assertEqual(result.failed, ("sol",))
        self.assertGreater(self.order.index("start:terra"), self.order.index("ready:sol"))

    async def test_missing_attachment_does_not_block_later_entries(self):
        plan = {**self.plan, "attachment_ids": ["missing", "two"]}

        async def resume(attachment_id, _pending):
            adapter = ReadyAdapter(self.order, "terra")
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        result = await ReattachCoordinator(self.runtime, resume).run(plan, "greg")

        self.assertEqual(result.ready, ("terra",))
        self.assertEqual(result.failed, ("missing",))

    async def test_unconfirmed_attachment_without_live_adapter_is_exited_and_handle_reused(self):
        self.assertTrue(self.db.claim_attachment("one", "new-generation"))
        self.db.set_attachment_status("one", "running", "new-generation")
        self.db.add_message("line", "greg", "human", "Continue the task.")

        async def unconfirmed_resume(_attachment_id, _pending):
            adapter = ReadyAdapter(self.order, "sol")
            adapter.att["runtime_owner"] = "new-generation"
            adapter.wait_startup_delivery_received = lambda: asyncio.Event().wait()
            return ResumedAttachment(adapter, True)

        result = await ReattachCoordinator(
            self.runtime, unconfirmed_resume, ready_timeout=0.01
        ).run(
            {**self.plan, "attachment_ids": ["one"]}, "greg"
        )

        self.assertEqual(result.unconfirmed, ("sol",))
        self.assertEqual(result.failed, ())
        self.assertEqual(result.ready, ())
        self.assertEqual(self.db.get_attachment("one")["status"], "exited")
        self.assertNotIn("one", self.runtime.reattaching)
        self.assertEqual(unique_handle(self.db, "line", "sol"), "sol")
        replacement = self.db.add_attachment(
            "replacement", "line", "sol", "fake", ["fake"], self.directory.name
        )
        self.assertEqual(replacement["name"], "sol")

    async def test_stale_adapter_from_another_generation_does_not_keep_handle_live(self):
        self.assertTrue(self.db.claim_attachment("one", "new-generation"))
        self.db.set_attachment_status("one", "running", "new-generation")
        self.db.add_message("line", "greg", "human", "Continue the task.")
        stale = ReadyAdapter(self.order, "sol")
        stale.att["runtime_owner"] = "previous-generation"
        self.runtime.live["one"] = stale

        async def unconfirmed_resume(_attachment_id, _pending):
            adapter = ReadyAdapter(self.order, "sol")
            adapter.att["runtime_owner"] = "new-generation"
            adapter.wait_startup_delivery_received = lambda: asyncio.Event().wait()
            return ResumedAttachment(adapter, True)

        result = await ReattachCoordinator(
            self.runtime, unconfirmed_resume, ready_timeout=0.01
        ).run(
            {**self.plan, "attachment_ids": ["one"]}, "greg"
        )

        self.assertEqual(result.unconfirmed, ("sol",))
        self.assertEqual(result.failed, ())
        self.assertEqual(result.ready, ())
        self.assertEqual(self.db.get_attachment("one")["status"], "exited")
        self.assertEqual(unique_handle(self.db, "line", "sol"), "sol")

    async def test_a_slow_process_is_left_running_and_the_sequence_advances(self):
        """Slow is not failed.

        This is the case that cost us three healthy agents in the first real
        dogfood. Readiness means "the adapter opened its claimed transcript",
        and a resumed codex writes that file lazily — its own source says the
        rollout "may not appear for many minutes". Stopping it at the timeout
        killed processes that were on their way back, and reported them as
        failures. The wait may run out of patience; it may not conclude from
        that that the process is broken.
        """
        adapters = {}

        async def resume(attachment_id, _pending):
            name = self.db.get_attachment(attachment_id)["name"]
            self.order.append(f"start:{name}")
            adapter = ReadyAdapter(self.order, name)
            if attachment_id == "one":
                adapter.wait_ready = lambda: asyncio.Event().wait()
            adapters[attachment_id] = adapter
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        result = await ReattachCoordinator(self.runtime, resume, ready_timeout=0.01).run(
            self.plan, "greg"
        )

        # The whole point: it is still alive and still attached.
        self.assertFalse(adapters["one"].stopped)
        self.assertIn("one", self.runtime.live)
        self.assertEqual(result.slow, ())
        self.assertEqual(result.unconfirmed, ("sol",))
        self.assertEqual(result.failed, ())
        self.assertEqual(result.ready, ("terra",))
        # And the sequence still advanced rather than stalling behind it.
        self.assertGreater(self.order.index("start:terra"), self.order.index("start:sol"))

    async def test_a_slow_process_is_reported_as_settling_not_as_lost(self):
        """What the room is told matters as much as what happens to the process:
        "could not reattach safely" reads as a casualty, and people act on it."""

        async def resume(attachment_id, _pending):
            name = self.db.get_attachment(attachment_id)["name"]
            adapter = ReadyAdapter(self.order, name)
            if attachment_id == "one":
                adapter.wait_ready = lambda: asyncio.Event().wait()
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        await ReattachCoordinator(self.runtime, resume, ready_timeout=0.01).run(self.plan, "greg")

        bodies = [message["body"] for message in self.db.list_messages("line")]
        self.assertTrue(
            any("continuation is still unconfirmed after 0.01s" in body for body in bodies),
            bodies,
        )
        self.assertTrue(any("1 continuation unconfirmed" in body for body in bodies), bodies)
        self.assertFalse(any("1 failed" in body for body in bodies), bodies)

    async def test_a_process_that_exits_is_still_a_failure(self):
        """The control for the two above. Loosening the timeout must not loosen
        the genuine case: a process that comes back and then dies has not
        reattached, and saying otherwise would be worse than the bug fixed."""
        adapters = {}

        async def resume(attachment_id, _pending):
            name = self.db.get_attachment(attachment_id)["name"]
            adapter = ReadyAdapter(self.order, name, ready=attachment_id != "one")
            adapters[attachment_id] = adapter
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        result = await ReattachCoordinator(self.runtime, resume).run(self.plan, "greg")

        self.assertEqual(result.failed, ("sol",))
        self.assertEqual(result.slow, ())
        self.assertTrue(adapters["one"].stopped)

    async def test_cancel_consumes_the_offer_without_starting_any_process(self):
        resume = AsyncMock()
        coordinator = ReattachCoordinator(self.runtime, resume)

        error = await coordinator.choose(
            "line",
            {"type": "reattach", "token": self.plan["token"], "action": "cancel"},
            "greg",
        )

        self.assertIsNone(error)
        self.assertIsNone(self.db.get_restart_plan())
        resume.assert_not_awaited()
        self.assertIn("declined process reattachment", self.db.list_messages("line")[-1]["body"])

    async def test_a_stale_token_cannot_consume_the_current_offer(self):
        coordinator = ReattachCoordinator(self.runtime, AsyncMock())

        error = await coordinator.choose(
            "line",
            {"type": "reattach", "token": "stale-token", "action": "accept"},
            "greg",
        )

        self.assertEqual(error, "that reattachment offer is no longer available")
        self.assertEqual(self.db.get_restart_plan(), self.plan)

    async def test_automatic_plan_runs_without_a_browser_and_manual_plan_does_not(self):
        coordinator = ReattachCoordinator(self.runtime, AsyncMock())

        self.assertIsNone(await coordinator.run_automatic())
        self.assertEqual(self.db.get_restart_plan(), self.plan)

        automatic = self.db.save_restart_plan(
            "line", ["one"], "Continue autonomously.", "automatic"
        )
        refused = await coordinator.choose(
            "line",
            {"type": "reattach", "token": automatic["token"], "action": "accept"},
            "greg",
        )
        self.assertEqual(refused, "that reattachment offer is no longer available")
        self.assertEqual(self.db.get_restart_plan(), automatic)

        async def resume(attachment_id, _pending):
            durable = self.db.get_restart_plan()
            self.assertEqual(durable["token"], automatic["token"])
            self.assertIsNotNone(durable["claim_owner"])
            adapter = ReadyAdapter(self.order, "sol")
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        coordinator = ReattachCoordinator(self.runtime, resume)
        self.assertIsNone(coordinator.offer("line"))
        result = await coordinator.run_automatic()

        self.assertEqual(result.ready, ("sol",))
        self.assertIsNone(self.db.get_restart_plan())
        bodies = [message["body"] for message in self.db.list_messages("line")]
        self.assertTrue(any("restart plan started automatic" in body for body in bodies))
        self.assertNotEqual(automatic["token"], self.plan["token"])

    async def test_automatic_plan_survives_an_unexpected_coordinator_failure(self):
        automatic = self.db.save_restart_plan(
            "line", ["one"], "Retry after a failed startup.", "automatic"
        )
        original_post = self.runtime.post_message
        self.runtime.post_message = AsyncMock(side_effect=RuntimeError("database unavailable"))
        try:
            with self.assertRaisesRegex(RuntimeError, "database unavailable"):
                await ReattachCoordinator(self.runtime, AsyncMock()).run_automatic()
        finally:
            self.runtime.post_message = original_post

        preserved = self.db.get_restart_plan()
        self.assertEqual(preserved["token"], automatic["token"])
        self.assertEqual(preserved["attempt_count"], 1)
        self.assertIsNone(preserved["claim_owner"])
        self.assertEqual(self.runtime.reattaching, set())

    async def test_unconfirmed_automatic_continuation_retries_once_then_stops(self):
        automatic = self.db.save_restart_plan(
            "line", ["one"], "Continue the durable recovery review.", "automatic"
        )

        async def resume(attachment_id, _pending):
            adapter = ReadyAdapter(self.order, "sol")
            adapter.wait_startup_delivery_received = lambda: asyncio.Event().wait()
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, True)

        coordinator = ReattachCoordinator(self.runtime, resume, ready_timeout=0.01)
        with self.assertRaisesRegex(ContinuationDeliveryPending, "preserved for one retry"):
            await coordinator.run_automatic()

        preserved = self.db.get_restart_plan()
        self.assertEqual(preserved["token"], automatic["token"])
        self.assertEqual(preserved["attempt_count"], 1)
        self.assertIn("one", self.runtime.reattaching)

        result = await coordinator.run_automatic()

        self.assertEqual(result.unconfirmed, ("sol",))
        self.assertIsNone(self.db.get_restart_plan())
        self.assertIn("one", self.runtime.live)
        self.assertNotIn("one", self.runtime.reattaching)
        warning = self.db.list_messages("line")[-1]["body"]
        self.assertIn("abandoned after 2 attempts", warning)
        self.assertIn("@sol", warning)
        self.assertIn("Continue the durable recovery review.", warning)

    async def test_final_unconfirmed_warning_distinguishes_live_and_exited_attachments(self):
        automatic = self.db.save_restart_plan(
            "line", ["one", "two"], "Continue after checking recovery.", "automatic"
        )
        previous = self.db.claim_restart_plan("automatic", "previous-attempt", 30)
        self.assertEqual(previous["attempt_count"], 1)
        self.assertTrue(
            self.db.release_restart_plan_claim(automatic["token"], "previous-attempt")
        )
        self.db.add_message("line", "greg", "human", "Continue both tasks.")

        async def resume(attachment_id, _pending):
            owner = f"current-{attachment_id}"
            self.assertTrue(self.db.claim_attachment(attachment_id, owner))
            self.assertTrue(self.db.set_attachment_status(attachment_id, "running", owner))
            name = self.db.get_attachment(attachment_id)["name"]
            adapter = ReadyAdapter(self.order, name)
            adapter.att["runtime_owner"] = owner
            adapter.wait_startup_delivery_received = lambda: asyncio.Event().wait()
            if attachment_id == "one":
                self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, True)

        result = await ReattachCoordinator(self.runtime, resume, ready_timeout=0.01).run_automatic()

        self.assertEqual(result.unconfirmed, ("sol", "terra"))
        self.assertEqual(self.db.get_attachment("one")["status"], "running")
        self.assertEqual(self.db.get_attachment("two")["status"], "exited")
        warning = self.db.list_messages("line")[-1]["body"]
        self.assertIn("live current-generation adapter were left active", warning)
        self.assertIn("plan-owned attachments without one were marked exited", warning)

    async def test_lease_is_checked_before_the_first_coordinator_effect(self):
        resume = AsyncMock()

        def lost_lease():
            raise RestartPlanLeaseLost("replaced")

        with self.assertRaisesRegex(RestartPlanLeaseLost, "replaced"):
            await ReattachCoordinator(self.runtime, resume).run(
                self.plan, None, lost_lease
            )

        resume.assert_not_awaited()
        self.assertEqual(self.db.list_messages("line"), [])
        self.assertEqual(self.runtime.reattaching, set())

    async def test_mentions_for_later_processes_are_queued_until_their_turn(self):
        adapters = {}

        async def resume(attachment_id, _pending):
            name = self.db.get_attachment(attachment_id)["name"]
            adapter = ReadyAdapter(self.order, name)
            adapters[attachment_id] = adapter
            self.runtime.live[attachment_id] = adapter
            self.db.set_attachment_status(attachment_id, "running", None)
            if attachment_id == "one":
                async def ready_after_post():
                    await self.runtime.post_message(
                        "line", "sol", "agent", "@terra continue after me"
                    )
                    return True

                adapter.wait_ready = ready_after_post
            return ResumedAttachment(adapter, False)

        await ReattachCoordinator(self.runtime, resume).run(self.plan, "greg")

        bodies = [message["body"] for message in self.db.list_messages("line")]
        self.assertFalse(any("@terra was mentioned but is not attached" in body for body in bodies))
        delivered = [
            message["body"]
            for batch in adapters["two"].deliveries
            for message in batch
        ]
        self.assertIn("@terra continue after me", delivered)


class FleetPlanTest(unittest.IsolatedAsyncioTestCase):
    """A restart stops every line, so a plan has to be able to cover every line."""

    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = Db(f"{self.directory.name}/partyline.db")
        self.runtime = ChatRuntime(self.db)
        self.order = []
        for conv_id, name in (("owner", "Owner line"), ("other", "Other line")):
            self.db.create_conversation(conv_id, name)
        async def swallow(messages):
            return None

        for ident, conv_id, name in (
            ("one", "owner", "sol"), ("two", "other", "terra")
        ):
            self.db.add_attachment(
                ident, conv_id, name, "fake", ["fake"], self.directory.name
            )
            self.db.set_attachment_status(ident, "running", None)
            # Each line's only live process: a person's plain post now reaches
            # it, so the stand-in must take a delivery.
            self.runtime.live[ident] = SimpleNamespace(att={}, deliver=swallow)

    async def asyncTearDown(self):
        self.db.close()
        self.directory.cleanup()

    def resumable_metadata(self):
        return {"fake": {"capabilities": {"resume": True}}}

    async def test_starting_implementer_survives_snapshot_and_failure_is_named(self):
        self.db._exec(
            "INSERT INTO task_reviews(conv_id,root_id,implementer_id,implementer_preset,"
            "policy,tag,status,created_at) "
            "VALUES('other','owner','two','fake','captain','task','implementing',0)"
        )
        self.db.set_attachment_status("two", "starting", None)
        self.runtime.live.pop("two")
        response = create_restart_plan(
            self.runtime, self.resumable_metadata(),
            RestartPlanRequest(conversation_id="owner", mode="automatic", scope="all"),
        )
        self.assertIn("two", [item.id for item in response.attachments])
        self.db.set_attachment_status("two", "exited", None)
        await self.runtime.shutdown()
        plan = self.db.get_restart_plan()
        self.assertIn("two", plan["attachment_ids"])
        self.db.mark_stale_attachments()
        self.runtime.live.clear()

        async def resume(ident, pending):
            if ident == "two":
                raise HTTPException(409, "never claimed a CLI session")
            adapter = ReadyAdapter(self.order, "sol")
            self.runtime.live[ident] = adapter
            return ResumedAttachment(adapter, False)

        result = await ReattachCoordinator(self.runtime, resume).run(plan, None)
        self.assertEqual(result.failed, ("terra",))
        summary = self.db.list_messages("owner")[-1]["body"]
        self.assertIn("terra: never claimed a CLI session", summary)
        self.assertNotIn("stopped", summary)

    async def test_dead_process_during_continuation_timeout_is_failure(self):
        self.db.save_restart_plan("owner", ["one"], "continue")
        self.db.mark_stale_attachments()
        self.runtime.live.clear()

        async def resume(ident, pending):
            adapter = ReadyAdapter(self.order, "sol")
            adapter.alive = lambda: False
            adapter.wait_ready = lambda: asyncio.Event().wait()
            self.runtime.live[ident] = adapter
            return ResumedAttachment(adapter, False)

        result = await ReattachCoordinator(self.runtime, resume, 0.01).run(
            self.db.get_restart_plan(), None
        )
        self.assertEqual(result.failed, ("sol",))
        self.assertEqual(result.unconfirmed, ())
        self.assertIn("sol: the process exited", self.db.list_messages("owner")[-1]["body"])

    def test_a_line_scoped_plan_still_covers_only_its_own_processes(self):
        response = create_restart_plan(
            self.runtime,
            self.resumable_metadata(),
            RestartPlanRequest(conversation_id="owner", mode="automatic"),
        )

        self.assertEqual([c.id for c in response.attachments], ["one"])

    def test_an_all_scoped_plan_covers_every_line_with_the_owner_first(self):
        response = create_restart_plan(
            self.runtime,
            self.resumable_metadata(),
            RestartPlanRequest(conversation_id="other", mode="automatic", scope="all"),
        )

        # Owner first: recovery walks the plan in order, so the line that asked
        # for the restart gets its processes back before anyone else's.
        self.assertEqual([c.id for c in response.attachments], ["two", "one"])
        self.assertEqual(
            [c.conversation_id for c in response.attachments], ["other", "owner"]
        )

    def test_a_fleet_plan_cannot_be_a_manual_offer(self):
        with self.assertRaises(Exception) as raised:
            create_restart_plan(
                self.runtime,
                self.resumable_metadata(),
                RestartPlanRequest(conversation_id="owner", mode="offer", scope="all"),
            )

        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("one tab", raised.exception.detail)

    def test_a_process_whose_adapter_cannot_resume_is_never_planned(self):
        with self.assertRaises(Exception) as raised:
            create_restart_plan(
                self.runtime,
                {"fake": {"capabilities": {}}},
                RestartPlanRequest(conversation_id="owner", mode="automatic", scope="all"),
            )

        self.assertEqual(raised.exception.status_code, 409)

    async def test_shutdown_snapshot_skips_detached_finished_and_restores_raw(self):
        self.db.create_conversation("done", "Finished task")
        self.db.add_attachment("finished", "done", "worker", "fake", ["fake"], self.directory.name)
        self.db._exec(
            "INSERT INTO task_reviews(conv_id,root_id,implementer_id,implementer_preset,"
            "policy,tag,status,created_at) "
            "VALUES('done','owner','finished','fake','captain','done','done',0)"
        )
        self.db.set_attachment_status("finished", "running", None)
        self.runtime.live["finished"] = SimpleNamespace(att={})
        self.db.add_attachment("helper", "other", "helper", "raw", ["raw"], self.directory.name)
        self.db.set_attachment_status("helper", "running", None)
        self.runtime.live["helper"] = SimpleNamespace(att={})
        self.db.save_restart_plan("owner", ["one", "two", "finished", "helper"], "resume")
        self.db.set_attachment_status("two", "detached", None)
        self.runtime.live.pop("two")
        from partyline.restart_scope import snapshot_shutdown_plan

        self.assertEqual(snapshot_shutdown_plan(self.db, self.runtime.live), {"one", "helper"})
        plan = self.db.get_restart_plan()
        self.assertEqual(plan["skipped"], ["detached", "finished task"])
        async def resume(ident, pending):
            adapter = ReadyAdapter(self.order, self.db.get_attachment(ident)["name"])
            self.runtime.live[ident] = adapter
            return ResumedAttachment(adapter, False)

        self.runtime.live.pop("helper")
        self.db.set_attachment_status("helper", "exited", None)
        self.runtime.live.pop("one")
        self.db.set_attachment_status("one", "exited", None)
        result = await ReattachCoordinator(self.runtime, resume).run(plan, None)
        self.assertEqual(result.failed, ())
        summary = self.db.list_messages("owner")[-1]["body"]
        self.assertIn("2 ready, 0 failed, 2 skipped", summary)
        self.assertIn("1 detached", summary)

    async def test_shutdown_marks_planned_stop_as_exit_and_leaves_detached_skipped(self):
        self.db.save_restart_plan("owner", ["one", "two"], "resume")
        self.db.set_attachment_status("two", "detached", None)
        self.runtime.live.pop("two")
        async def stop():
            await self.runtime.status_callback("one", "owner", None)("detached")
        self.runtime.live["one"].stop = stop

        with self.assertLogs("partyline.attachment_stop_audit", level="INFO") as logs:
            await self.runtime.shutdown()

        self.assertIn("attachment=one source=restart.shutdown caller=none", logs.output[0])
        self.assertIn("status committed attachment=one status=exited", logs.output[1])
        self.assertEqual(self.db.get_attachment("one")["status"], "exited")
        self.assertEqual(self.db.get_restart_plan()["attachment_ids"], ["one"])
        self.assertEqual(self.db.get_restart_plan()["skipped"], ["detached"])

    def test_planning_includes_live_raw_helpers(self):
        self.db.add_attachment("helper", "owner", "helper", "raw", ["raw"], self.directory.name)
        self.db.set_attachment_status("helper", "running", None)
        self.runtime.live["helper"] = SimpleNamespace(att={})
        metadata = {**self.resumable_metadata(), "raw": {"capabilities": {"listens": False}}}
        response = create_restart_plan(self.runtime, metadata,
                                       RestartPlanRequest(conversation_id="owner", mode="automatic"))
        self.assertEqual([item.id for item in response.attachments], ["one", "helper"])

    async def test_recovery_reaches_both_lines_and_reads_each_ones_own_history(self):
        # Unread history: written past routing, since a person's plain post on a
        # line with one live process would otherwise be delivered on the spot.
        self.db.add_message("owner", "greg", "human", "owner side news")
        self.db.add_message("other", "greg", "human", "other side news")
        plan = self.db.save_restart_plan("owner", ["one", "two"], "Continue.")
        self.db.mark_stale_attachments()
        self.runtime.live.clear()
        seen = {}

        async def resume(attachment_id, pending):
            name = self.db.get_attachment(attachment_id)["name"]
            seen[name] = [message["body"] for message in pending]
            adapter = ReadyAdapter(self.order, name)
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        result = await ReattachCoordinator(self.runtime, resume).run(plan, "greg")

        self.assertEqual(result.ready, ("sol", "terra"))
        # Each process is continued against its own line's history, not the
        # owning line's.
        self.assertIn("owner side news", seen["sol"])
        self.assertNotIn("other side news", seen["sol"])
        self.assertIn("other side news", seen["terra"])
        self.assertNotIn("owner side news", seen["terra"])

    async def test_every_covered_line_is_told_the_restart_happened(self):
        plan = self.db.save_restart_plan("owner", ["one", "two"], "Continue.")
        self.db.mark_stale_attachments()
        self.runtime.live.clear()

        async def resume(attachment_id, _pending):
            name = self.db.get_attachment(attachment_id)["name"]
            adapter = ReadyAdapter(self.order, name)
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        await ReattachCoordinator(self.runtime, resume).run(plan, "greg")

        for conv_id, handle, stranger in (
            ("owner", "sol", "terra"), ("other", "terra", "sol")
        ):
            bodies = [
                row["body"] for row in self.db.messages_after(conv_id, 0)
                if row["sender_type"] == "system"
            ]
            joined = "\n".join(bodies)
            self.assertIn("accepted sequential reattachment", joined)
            self.assertIn("finished", joined)
            self.assertIn(f"@{handle} is ready", joined)
            # A line hears about its own processes, not the other line's.
            self.assertNotIn(f"@{stranger} is ready", joined)

    async def test_an_attachment_deleted_before_recovery_fails_without_stopping_the_run(self):
        plan = self.db.save_restart_plan("owner", ["missing", "two"], "Continue.")

        async def resume(attachment_id, _pending):
            adapter = ReadyAdapter(self.order, "terra")
            self.runtime.live[attachment_id] = adapter
            return ResumedAttachment(adapter, False)

        result = await ReattachCoordinator(self.runtime, resume).run(plan, "greg")

        self.assertEqual(result.failed, ("missing",))
        self.assertEqual(result.ready, ("terra",))


if __name__ == "__main__":
    unittest.main()
