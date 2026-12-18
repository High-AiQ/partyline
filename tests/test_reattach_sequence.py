"""Rotation eligibility during and after automatic restart recovery."""

import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from partyline.compaction_rotation import blocker
from partyline.db import Db
from partyline.reattach import (
    ContinuationDeliveryPending,
    ReattachCoordinator,
    ResumedAttachment,
)
from partyline.restart_lease import RestartPlanLeaseLost, narrow_restart_plan
from partyline.runtime import ChatRuntime
from tests.test_reattach import ReadyAdapter


class RestartRotationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Db(f"{directory.name}/test.db")
        self.addCleanup(self.db.close)
        self.db.create_conversation("line", "Line")
        self.runtime = ChatRuntime(self.db)
        self.ids = ["three", "one", "two"]
        for ident in self.ids:
            self.db.add_attachment(ident, "line", f"agent-{ident}", "fake", ["fake"], directory.name)
            self.db.set_attachment_status(ident, "exited", None)
        self.plan = self.db.save_restart_plan("line", self.ids, "Continue work.", "automatic")

    def blocked_by(self, ident):
        return blocker(self.runtime, self.db.get_attachment(ident))

    async def resume(self, ident, pending):
        adapter = ReadyAdapter([], ident)
        self.runtime.live[ident] = adapter
        if ident == "one":
            adapter.wait_startup_delivery_received = AsyncMock(side_effect=TimeoutError)
        return ResumedAttachment(adapter, True)

    async def test_partial_retry_keeps_only_unconfirmed_attachment(self):
        coordinator = ReattachCoordinator(self.runtime, self.resume)
        with (
            self.assertLogs("partyline.continuation_delivery"),
            self.assertRaises(ContinuationDeliveryPending),
        ):
            await coordinator.run_automatic()

        self.assertEqual(self.db.get_restart_plan(), {
            **self.plan, "attempt_count": 1, "attachment_ids": ["one"],
        })
        self.assertEqual(self.runtime.reattaching, {"one"})
        self.assertIn("2 ready", self.db.list_messages("line")[-1]["body"])
        self.assertEqual(self.blocked_by("three"), "")
        self.assertEqual(self.blocked_by("two"), "")
        self.assertEqual(self.blocked_by("one"), "it is being restored")

    async def test_retry_preserves_order_and_omits_failed_and_slow_attachments(self):
        self.db.save_restart_plan("line", [*self.ids, "missing"], "Continue work.", "automatic")

        async def resume(ident, pending):
            adapter = ReadyAdapter([], ident)
            self.runtime.live[ident] = adapter
            if ident == "one":
                adapter.wait_ready = AsyncMock(side_effect=TimeoutError)
            else:
                adapter.wait_startup_delivery_received = AsyncMock(side_effect=TimeoutError)
            return ResumedAttachment(adapter, True)

        with (
            self.assertLogs("partyline.continuation_delivery"),
            self.assertRaises(ContinuationDeliveryPending),
        ):
            await ReattachCoordinator(self.runtime, resume).run_automatic()
        self.assertEqual(self.db.get_restart_plan()["attachment_ids"], ["three", "two"])
        self.assertEqual(self.runtime.reattaching, {"three", "two"})
        self.assertIn("1 still settling, 1 failed", self.db.list_messages("line")[-1]["body"])

    async def test_retry_cannot_narrow_a_successor_claim(self):
        async def resume(ident, pending):
            if ident == self.ids[-1]:
                plan = self.db.get_restart_plan()
                self.db.release_restart_plan_claim(plan["token"], plan["claim_owner"])
                self.successor = self.db.claim_restart_plan("automatic", "next", 60)
            return await self.resume(ident, pending)

        with (
            self.assertLogs("partyline.continuation_delivery"),
            self.assertRaises(RestartPlanLeaseLost),
        ):
            await ReattachCoordinator(self.runtime, resume).run_automatic()
        self.assertEqual(self.db.get_restart_plan(), self.successor)

    def test_expired_claim_cannot_narrow_plan(self):
        with patch("time.time", return_value=100):
            plan = self.db.claim_restart_plan("automatic", "owner", 10)
        with patch("time.time", return_value=110), self.assertRaises(RestartPlanLeaseLost):
            narrow_restart_plan(self.db, plan, ("one",))
        self.assertEqual(self.db.get_restart_plan(), plan)

    def test_same_owner_cannot_narrow_replacement_with_old_token(self):
        plan = self.db.claim_restart_plan("automatic", "owner", 60)
        self.db.save_restart_plan("line", ["two"], "Replacement.", "automatic")
        replacement = self.db.claim_restart_plan("automatic", "owner", 60)
        with self.assertRaises(RestartPlanLeaseLost):
            narrow_restart_plan(self.db, plan, ("one",))
        self.assertEqual(self.db.get_restart_plan(), replacement)

    def test_offer_blocks_only_named_attachments(self):
        self.db.save_restart_plan("line", ["two"], "Continue work.", "offer")
        self.assertIn("restart plan", self.blocked_by("two"))
        self.assertEqual(self.blocked_by("one"), "")

    def test_automatic_plan_blocks_before_first_attempt_and_during_active_claim(self):
        self.assertIn("restart plan", self.blocked_by("two"))
        with patch("time.time", return_value=100):
            self.db.claim_restart_plan("automatic", "owner", 10)
            self.assertIn("restart plan", self.blocked_by("two"))
        with patch("time.time", return_value=110):
            self.assertEqual(self.blocked_by("two"), "")

    def test_legacy_preserved_plan_does_not_block_ready_attachments(self):
        self.db.claim_restart_plan("automatic", "owner", 60)
        self.db.release_restart_plan_claim(self.plan["token"], "owner")
        self.runtime.reattaching.add("one")
        self.assertEqual(self.blocked_by("two"), "")
        self.assertEqual(self.blocked_by("one"), "it is being restored")
