"""The guard that stops a direct action batch when the screen diverges between its steps."""

import asyncio
import base64
import json
import unittest
from unittest.mock import AsyncMock, patch

from partyline import desktop_drive_act_guard as guard, desktop_drive_agent_ops as ops
from partyline.desktop_drive_decision_local import frame_divergence
from partyline.desktop_drive_decisions import DecisionError, StepDecision
from partyline.desktop_drive_protocol import decode_binary
from partyline.desktop_drive_uia import resolve_uia
from tests.test_desktop_drive_agent_ops import AgentOpsCase, act_body
from tests.test_desktop_drive_engine import frame
from tests.test_desktop_drive_mid_batch_gate import overlay_jpeg, solid_jpeg

CLICKS = [("click", {"x": n, "y": n}) for n in (10, 20, 30)]
GO_ON = StepDecision(replan=False, replan_checked=True)
STOP = StepDecision(replan=True, replan_checked=True)


class ActGuardTests(AgentOpsCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.base, self.typed = solid_jpeg(240), solid_jpeg(238)
        self.modal, self.modal_typed = overlay_jpeg(240), overlay_jpeg(238)
        for a, b, large in ((self.base, self.typed, False), (self.modal, self.modal_typed, False),
                            (self.base, self.modal, True), (self.base, self.modal_typed, True)):
            self.assertEqual(frame_divergence(a, b) >= guard.ACT_DIVERGENCE_THRESHOLD, large)
        self.session.device["capabilities"] = ["drive", "drive_uia"]
        self.session.latest = self.session.latest[0], self.base
        settle = patch.object(guard, "ACT_SETTLE_S", 0)  # no test waits for a frame that never comes
        settle.start()
        self.addCleanup(settle.stop)

    def show(self, jpeg):
        seq = self.session.latest[0].seq + 1
        self.session.frame(decode_binary(frame(self.session.id, seq))[0], jpeg)

    def frames_after_commands(self, *jpegs):
        """The nth command repaints the screen with the nth frame; UIA requests get one dialog button."""
        original, pending = self.session._send_raw, list(jpegs)

        async def send(wire):
            if wire["type"] == "drive_uia_request":
                resolve_uia(self.session, {
                    "req_id": wire["req_id"], "ok": True, "window": {"title": "Confirm"},
                    "elements": [{"name": "Cancel", "role": "Button", "cx": 40, "cy": 30}]})
                return
            await original(wire)
            if wire["type"] == "drive_cmd" and pending and (jpeg := pending.pop(0)) is not None:
                self.show(jpeg)

        self.session._send_raw = send

    async def run_batch(self, *steps, verdict=GO_ON, **kwargs):
        evaluate = AsyncMock(side_effect=verdict if isinstance(verdict, Exception) else None,
                             return_value=verdict)
        with patch.object(guard, "evaluate_step", evaluate), \
                patch.object(guard.httpx, "AsyncClient", wraps=guard.httpx.AsyncClient) as client:
            out = await ops.act(self.session, None, act_body(*steps, **kwargs))
        self.clients = client.call_count
        return out, evaluate

    def assert_completed(self, out, count):
        self.assertEqual((out["ok"], out["status"], len(out["executed"])), (True, "done", count))
        self.assertNotIn("aborted_mid_batch", out)

    async def test_small_changes_and_stationary_screens_cost_nothing(self):
        self.frames_after_commands(self.typed, None, self.base)
        out, evaluate = await self.run_batch(*CLICKS)
        self.assert_completed(out, 3)
        evaluate.assert_not_awaited()
        self.assertEqual(self.clients, 0)
        self.hub.runtime.db.get_setting.assert_not_called()

    async def test_unexpected_dialog_aborts_and_returns_its_controls(self):
        self.frames_after_commands(None, self.modal)
        steps = [("hold_key", {"key": "shift"}), *CLICKS]
        out, evaluate = await self.run_batch(*steps, verdict=STOP)
        self.assertEqual((out["ok"], out["status"], out["aborted_mid_batch"]), (False, "diverged", True))
        self.assertEqual(out["summary"], "Aborted after 2 of 4 actions: unexpected screen change before "
                                         "next queued step; inspect returned controls.")
        self.assertEqual([e["verb"] for e in out["executed"]], ["hold", "click"])
        self.assertEqual([verb for verb, _ in self.commands()], ["hold", "click", "release"])
        self.assertEqual((out["window"]["title"], out["elements"][0]["name"]), ("Confirm", "Cancel"))
        self.assertEqual(base64.b64decode(out["image_b64"]), self.modal)
        self.assertTrue(out["screen_changed"])
        self.assertEqual((out["held"], self.session.busy), ([], False))
        hud = [m for m in self.sent if m["type"] == "drive_hud"][-1]
        self.assertEqual((hud["status"], hud["text"]), ("idle", out["summary"]))
        evaluate.assert_awaited_once()
        asked = evaluate.await_args.kwargs
        self.assertEqual((asked["include_step_done"], asked["include_replan"]), (False, True))
        self.assertEqual((asked["prev_jpeg"], asked["jpeg"]), (self.base, self.modal))
        self.assertEqual([s["args"]["x"] for s in asked["remaining"]], [20, 30])
        self.assertEqual(asked["on_usage"], self.session.record_usage)
        self.assertTrue(evaluate.await_args.args[0].is_closed)

    async def test_abort_without_look_after_stays_compact(self):
        self.frames_after_commands(self.modal)
        out, _ = await self.run_batch(*CLICKS, verdict=STOP, look_after=False)
        self.assertTrue(out["aborted_mid_batch"])
        self.assertNotIn("elements", out)

    async def test_approved_shift_becomes_the_new_baseline(self):
        self.frames_after_commands(self.modal, self.modal_typed, self.modal)
        out, evaluate = await self.run_batch(*CLICKS)
        self.assert_completed(out, 3)
        evaluate.assert_awaited_once()

    async def judge_while_the_screen_moves(self, *during, last=GO_ON):
        """Each decision call sees the next frame land before it answers; the final one answers `last`."""
        self.frames_after_commands(self.modal)
        pending, judged = list(during), []

        async def evaluate(*_args, **asked):
            judged.append(asked["jpeg"])
            if pending:
                self.show(pending.pop(0))
                return GO_ON
            return last

        with patch.object(guard, "evaluate_step", evaluate):
            return await ops.act(self.session, None, act_body(*CLICKS)), judged

    async def test_a_dialog_that_lands_during_the_decision_is_judged_too(self):
        out, judged = await self.judge_while_the_screen_moves(self.base, last=STOP)
        self.assertEqual((out["status"], len(out["executed"])), ("diverged", 1))
        self.assertEqual([verb for verb, _ in self.commands()], ["click"])
        self.assertEqual(judged, [self.modal, self.base])

    async def test_a_small_change_during_the_decision_needs_no_second_one(self):
        out, judged = await self.judge_while_the_screen_moves(self.modal_typed, last=STOP)
        self.assert_completed(out, 3)
        self.assertEqual(judged, [self.modal])

    async def test_a_constantly_moving_screen_cannot_hold_a_step_forever(self):
        out, judged = await self.judge_while_the_screen_moves(*[self.base, self.modal] * 10)
        self.assert_completed(out, 3)
        # Three approvals release the second click; later steps are bounded the same way.
        self.assertEqual(len(judged), 2 * guard.MAX_STEP_CHECKS)

    async def test_one_client_serves_every_check_in_a_batch(self):
        self.frames_after_commands(self.modal, self.base)
        out, evaluate = await self.run_batch(*CLICKS)
        self.assert_completed(out, 3)
        self.assertEqual((evaluate.await_count, self.clients), (2, 1))
        self.hub.runtime.db.get_setting.assert_called_once()

    async def test_steps_that_expect_or_cause_no_change_are_not_checked(self):
        click = CLICKS[0]
        for steps in ((click, ("wait_for", {"text": "Confirm"})), (("wait", {"ms": 1}), click), (click,)):
            with self.subTest(steps=steps):
                self.session.latest = self.session.latest[0], self.base
                self.frames_after_commands(self.modal)
                out, evaluate = await self.run_batch(*steps, verdict=STOP)
                self.assert_completed(out, len(steps))
                evaluate.assert_not_awaited()

    async def test_opt_out_ignores_a_large_shift(self):
        self.frames_after_commands(self.modal)
        out, evaluate = await self.run_batch(*CLICKS, verdict=STOP, guard_divergence=False)
        self.assert_completed(out, 3)
        evaluate.assert_not_awaited()

    async def test_undecodable_frames_are_not_judged(self):
        self.frames_after_commands(b"mock-a", b"mock-b")
        out, evaluate = await self.run_batch(*CLICKS, verdict=STOP)
        self.assert_completed(out, 3)
        evaluate.assert_not_awaited()

    async def test_failed_decisions_let_the_batch_finish(self):
        for error in (TimeoutError(), RuntimeError("broken")):
            with self.subTest(error=error):
                self.session.latest = self.session.latest[0], self.base
                self.frames_after_commands(self.modal)
                out, evaluate = await self.run_batch(*CLICKS, verdict=error)
                self.assert_completed(out, 3)
                evaluate.assert_awaited_once()

    async def test_provider_timeout_fails_open_through_the_real_evaluator(self):
        self.hub.runtime.db.get_setting.return_value = json.dumps(
            {"decision_model": "gemini:gemini-decision-2"})
        self.frames_after_commands(self.modal)
        ask = AsyncMock(side_effect=DecisionError("decision request timed out"))
        with patch("partyline.desktop_drive_decisions.ask_decisions", ask):
            out = await ops.act(self.session, None, act_body(*CLICKS))
        self.assert_completed(out, 3)
        ask.assert_awaited_once()

    async def test_a_frame_that_lands_just_after_the_ack_is_seen(self):
        original = self.session._send_raw

        async def send(wire):
            await original(wire)
            if wire["type"] == "drive_cmd":
                asyncio.get_running_loop().call_soon(self.show, self.modal)

        self.session._send_raw = send
        with patch.object(guard, "ACT_SETTLE_S", 5):  # the frame ends the wait, not the clock
            out, evaluate = await self.run_batch(*CLICKS, verdict=STOP, include_elements=False)
        self.assertTrue(out["aborted_mid_batch"])
        self.assertEqual(len(out["executed"]), 1)
        evaluate.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
