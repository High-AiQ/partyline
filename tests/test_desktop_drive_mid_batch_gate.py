"""Mid-batch replan visual divergence gate tests."""

import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image, ImageDraw

from partyline.desktop_drive_decision_local import frame_divergence
from partyline.desktop_drive_decisions import DecisionAnswer
from partyline.desktop_drive_guard import REPLAN_VISUAL_GATE
from partyline.desktop_drive_protocol import decode_binary
from partyline.desktop_drive_subgoal import SubGoal
from tests.test_desktop_drive_engine import EngineTestCase, frame


def solid_jpeg(gray: int, size=(640, 360)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (gray, gray, gray)).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def overlay_jpeg(gray: int, size=(640, 360)) -> bytes:
    img = Image.new("RGB", size, (gray, gray, gray))
    ImageDraw.Draw(img).rectangle((160, 80, 480, 280), fill=(25, 25, 25))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


class MidBatchVisualGateTests(EngineTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self._orig_send = self.session.device["socket"].send_json
        self.base = solid_jpeg(240)
        self.step1 = solid_jpeg(239)
        self.step2 = solid_jpeg(238)
        self.step3 = solid_jpeg(237)
        self.modal = overlay_jpeg(240)
        # Ensure test frames sit cleanly on each side of REPLAN_VISUAL_GATE.
        self.assertGreater(frame_divergence(self.base, self.step1), 0.0)
        self.assertLess(frame_divergence(self.base, self.step1), REPLAN_VISUAL_GATE)
        self.assertGreaterEqual(frame_divergence(self.base, self.step2), REPLAN_VISUAL_GATE)
        self.assertLess(frame_divergence(self.step2, self.step3), REPLAN_VISUAL_GATE)
        self.assertGreaterEqual(frame_divergence(self.base, self.modal), REPLAN_VISUAL_GATE)

    def _set_frames(self, frames: list[bytes]):
        meta, _ = decode_binary(frame(self.session.id, 1))
        meta = SimpleNamespace(**{**vars(meta), "width": 640, "height": 360})
        self.session.ack_seq = -1
        self.session.changed.clear()
        self.session.latest = (meta, frames[0])
        self.session.frame_for_turn = AsyncMock(side_effect=lambda _turn, **_kw: self.session.latest)
        socket = self.session.device["socket"]
        orig_send = self._orig_send
        idx = 0

        async def send_json(message):
            nonlocal idx
            await orig_send(message)
            if message["type"] == "drive_cmd" and idx + 1 < len(frames):
                idx += 1
                m, _ = decode_binary(frame(self.session.id, idx + 1))
                m = SimpleNamespace(**{**vars(m), "width": 640, "height": 360})
                self.session.frame(m, frames[idx])

        socket.send_json = send_json

    async def _run(self, turns, goal, decision_model="gemini:gemini-decision-2", verdict=None):
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna",
            "decision_model": decision_model,
        })
        prompts = []

        async def plan(_client, _settings, prompt, _jpeg, **_opts):
            prompts.append(json.loads(prompt))
            for item in turns[min(len(prompts), len(turns)) - 1]:
                yield item

        ret = verdict or SimpleNamespace(step_done=False, replan=False, summary="Done")
        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch("partyline.desktop_drive_loop.evaluate_step",
                      AsyncMock(return_value=ret)) as evaluate:
            result = await self.session.run(text="complete form", goal=goal)
        return result, evaluate, prompts

    async def test_small_deltas_skip_cloud_and_cumulative_drift_triggers_replan_only(self):
        self._set_frames([self.base, self.step1, self.step2, self.step3])
        goal = SubGoal(controls=True, skip_step_eval=True, mid_batch_replan=True)
        turns = (["move 1 1\n", "move 2 2\n", "move 3 3\n", "move 4 4\n"], ['done "ok"\n'])
        result, evaluate, prompts = await self._run(turns, goal)

        self.assertTrue(result.ok, result.summary)
        self.assertEqual(len(prompts), 2)
        self.assertEqual(len(result.actions), 4)
        # step1 skipped (<0.005); step2 checked against base (>=0.005); step3 skipped against step2 (<0.005).
        evaluate.assert_awaited_once()
        asked = evaluate.await_args.kwargs
        self.assertIs(asked["include_step_done"], False)
        self.assertIs(asked["include_replan"], True)
        self.assertEqual(asked["jpeg"], self.step2)
        self.assertEqual(asked["remaining"][0]["args"]["x"], 3)

    async def test_large_divergence_aborts_batch_on_replan_true(self):
        self._set_frames([self.base, self.modal, self.modal])
        goal = SubGoal(controls=True, skip_step_eval=True, mid_batch_replan=True)
        turns = (["click 10 10\n", "click 20 20\n", "click 30 30\n"], ['done "handled"\n'])
        verdict = SimpleNamespace(step_done=False, replan=True, summary="Done")
        result, evaluate, prompts = await self._run(turns, goal, verdict=verdict)

        self.assertTrue(result.ok, result.summary)
        self.assertEqual(result.summary, "handled")
        self.assertEqual(len(prompts), 2)
        self.assertEqual(len(result.actions), 1)
        evaluate.assert_awaited_once()
        self.assertIs(evaluate.await_args.kwargs["include_step_done"], False)
        self.assertIs(evaluate.await_args.kwargs["include_replan"], True)

    async def test_non_jpeg_frame_still_triggers_cloud_replan_check(self):
        self._set_frames([b"mock-a", b"mock-b"])
        goal = SubGoal(controls=True, skip_step_eval=True, mid_batch_replan=True)
        result, evaluate, _ = await self._run((["move 1 1\n", "move 2 2\n"], ['done "ok"\n']), goal)

        self.assertTrue(result.ok, result.summary)
        evaluate.assert_awaited_once()
        self.assertIs(evaluate.await_args.kwargs["include_step_done"], False)
        self.assertIs(evaluate.await_args.kwargs["include_replan"], True)

    async def test_skip_step_eval_false_gates_mid_batch_but_runs_post_turn_step_done(self):
        # Small mid-batch typing delta skips the mid-batch cloud call even when evaluate=True,
        # while the post-turn step_done check still fires and completes the directive in 1 turn —
        # even when the final action emits no new frame and ack_seq advances to the skipped frame.
        goal_eval = SubGoal(controls=True, skip_step_eval=False, mid_batch_replan=True)
        verdict = SimpleNamespace(step_done=True, replan=False, summary="Done", replan_checked=True)
        for name, frames, batch in (
            ("with trailing frame", [self.base, self.step1, self.step1], ["move 1 1\n", "move 2 2\n"]),
            ("final action emits no frame", [self.base, self.step1], ['type "a"\n', "move 2 2\n"]),
        ):
            with self.subTest(name):
                self._set_frames(frames)
                result, evaluate, prompts = await self._run(
                    (batch, ['done "fallback"\n']), goal_eval, verdict=verdict)
                self.assertTrue(result.ok, result.summary)
                self.assertEqual(len(prompts), 1)
                self.assertEqual(len(result.actions), 2)
                evaluate.assert_awaited_once()
                asked = evaluate.await_args.kwargs
                self.assertIs(asked["include_replan"], False)
                self.assertEqual(asked["remaining"], [])
                self.assertEqual(asked["jpeg"], self.step1)

    async def test_skip_step_eval_false_large_shift_evaluates_both_and_replans(self):
        self._set_frames([self.base, self.modal, self.modal])
        goal_eval = SubGoal(controls=True, skip_step_eval=False, mid_batch_replan=True)
        verdict = SimpleNamespace(step_done=False, replan=True, summary="Done", replan_checked=True)
        result, evaluate, prompts = await self._run(
            (["click 10 10\n", "click 20 20\n", "click 30 30\n"], ['done "handled"\n']),
            goal_eval, verdict=verdict)
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(result.summary, "handled")
        self.assertEqual(len(prompts), 2)
        self.assertEqual(len(result.actions), 1)
        self.assertIs(evaluate.await_args_list[0].kwargs["include_step_done"], True)
        self.assertIs(evaluate.await_args_list[0].kwargs["include_replan"], True)

    async def test_skip_step_eval_false_non_jpeg_and_local_or_fake_keep_existing_behavior(self):
        # When skip_step_eval=False and frames are non-JPEG (div is None), cloud still evaluates both.
        self._set_frames([b"mock-a", b"mock-b"])
        goal_eval = SubGoal(controls=True, skip_step_eval=False, mid_batch_replan=True)
        result, evaluate, _ = await self._run((["move 1 1\n", "move 2 2\n"], ['done "ok"\n']), goal_eval)
        self.assertTrue(result.ok, result.summary)
        evaluate.assert_awaited_once()
        self.assertIs(evaluate.await_args.kwargs["include_step_done"], True)
        self.assertIs(evaluate.await_args.kwargs["include_replan"], True)

        # When decision_model is local or fake, skip_step_eval=True does not apply the visual gate.
        goal_skip = SubGoal(controls=True, skip_step_eval=True, mid_batch_replan=True)
        for model in ("local", "fake", "fake:continue"):
            self._set_frames([self.base, self.step1])
            result, evaluate, _ = await self._run(
                (["move 1 1\n", "move 2 2\n"], ['done "ok"\n']), goal_skip, decision_model=model)
            self.assertTrue(result.ok, result.summary)
            evaluate.assert_awaited_once()
            self.assertIs(evaluate.await_args.kwargs["include_step_done"], False)
            self.assertIs(evaluate.await_args.kwargs["include_replan"], True)

    async def test_timeout_or_missing_replan_preserves_baseline_for_retry(self):
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna",
            "decision_model": "gemini:gemini-decision-2",
        })
        goal = SubGoal(controls=True, skip_step_eval=True, mid_batch_replan=True)
        for first_outcome in (
            httpx.ReadTimeout("timeout"),
            {},
            {"replan": DecisionAnswer(None, 0.0)},
        ):
            with self.subTest(first_outcome=first_outcome):
                self._set_frames([self.base, self.modal, self.modal])
                calls = 0

                async def fake_ask(*_args, outcome=first_outcome, **_kwargs):
                    nonlocal calls
                    calls += 1
                    if calls == 1:
                        if isinstance(outcome, BaseException):
                            raise outcome
                        return outcome
                    return {"replan": DecisionAnswer(True, 0.95)}

                prompts = []

                async def plan(_client, _settings, prompt, _jpeg, _prompts=prompts, **_opts):
                    _prompts.append(json.loads(prompt))
                    if len(_prompts) == 1:
                        yield "click 10 10\n"
                        yield "click 20 20\n"
                        yield "click 30 30\n"
                    else:
                        yield 'done "recovered"\n'

                with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                        patch("partyline.desktop_drive_decisions.ask_decisions", fake_ask):
                    result = await self.session.run(text="complete form", goal=goal)
                self.assertTrue(result.ok, result.summary)
                self.assertEqual(result.summary, "recovered")
                self.assertEqual(calls, 2)
                self.assertEqual(len(result.actions), 2)
                self.assertEqual(len(prompts), 2)

    async def test_approved_modal_advances_baseline_so_followup_small_edit_skips(self):
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna",
            "decision_model": "gemini:gemini-decision-2",
        })
        modal_small = overlay_jpeg(239)
        self.assertLess(frame_divergence(self.modal, modal_small), REPLAN_VISUAL_GATE)
        self._set_frames([self.base, self.modal, modal_small])
        goal = SubGoal(controls=True, skip_step_eval=True, mid_batch_replan=True)
        calls = 0

        async def fake_ask(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            return {"replan": DecisionAnswer(False, 0.95)}

        prompts = []

        async def plan(_client, _settings, prompt, _jpeg, **_opts):
            prompts.append(json.loads(prompt))
            if len(prompts) == 1:
                yield "move 1 1\n"
                yield "move 2 2\n"
                yield "move 3 3\n"
            else:
                yield 'done "ok"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch("partyline.desktop_drive_decisions.ask_decisions", fake_ask):
            result = await self.session.run(text="complete form", goal=goal)
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(calls, 1)
        self.assertEqual(len(result.actions), 3)

    def _frame_before_ack(self, data: bytes):
        """The first command repaints the screen while it still runs, so its ACK arrives after the frame."""
        socket = self.session.device["socket"]

        async def send_json(message):
            if message["type"] == "drive_cmd" and self.session.latest[0].seq == 1:
                self.session.frame(decode_binary(frame(self.session.id, 2))[0], data)
            await self._orig_send(message)

        socket.send_json = send_json

    async def test_frame_that_lands_before_the_ack_is_checked_mid_batch(self):
        self._set_frames([self.base])
        self._frame_before_ack(self.modal)
        goal = SubGoal(controls=True, skip_step_eval=True, mid_batch_replan=True)
        verdict = SimpleNamespace(step_done=False, replan=True, summary="Done")
        result, evaluate, _ = await self._run(
            (["click 10 10\n", "click 20 20\n"], ['done "handled"\n']), goal, verdict=verdict)
        self.assertEqual((result.summary, len(result.actions)), ("handled", 1))
        evaluate.assert_awaited_once()
        self.assertEqual(evaluate.await_args.kwargs["jpeg"], self.modal)

    async def test_frame_that_lands_before_the_dispatch_is_not_checked_mid_batch(self):
        self._set_frames([self.base])
        prompts = []

        async def plan(_client, _settings, prompt, _jpeg, **_opts):
            prompts.append(prompt)
            if len(prompts) == 1:
                self.session.frame(decode_binary(frame(self.session.id, 2))[0], self.modal)
                yield "click 10 10\n"
                yield "click 20 20\n"
            else:
                yield 'done "ok"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch("partyline.desktop_drive_loop.evaluate_step", AsyncMock()) as evaluate:
            result = await self.session.run(text="complete form", goal=SubGoal(
                controls=True, skip_step_eval=True, mid_batch_replan=True))
        self.assertEqual((result.summary, len(result.actions)), ("ok", 2))
        evaluate.assert_not_awaited()

    async def test_deferred_frame_is_compared_once_per_batch(self):
        self._set_frames([self.base])
        self._frame_before_ack(self.step1)
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna", "decision_model": "gemini:gemini-decision-2"})
        verdict = SimpleNamespace(step_done=False, replan=False, summary="Done", replan_checked=True)
        with patch("partyline.desktop_drive_guard.frame_divergence", wraps=frame_divergence) as compared:
            # A wait_for step sends no command, so only the deferral can rule the frame out again.
            with patch("partyline.desktop_drive_subgoal.run_semantic", AsyncMock(return_value=None)):
                result, _, _ = await self._run(
                    (["click 10 10\n", 'wait_for {"text": "a"}\n', 'wait_for {"text": "b"}\n'],
                     ['done "ok"\n']), SubGoal(controls=True), verdict=verdict)
        self.assertTrue(result.ok, result.summary)
        compared.assert_called_once()
