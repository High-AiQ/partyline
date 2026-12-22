import asyncio
import io
import json
from unittest.mock import Mock, patch

import httpx
from PIL import Image

from partyline.desktop_drive_decisions import DecisionAnswer, DecisionError
from partyline.desktop_drive_protocol import Ack, decode_binary
from tests.test_desktop_drive_engine import EngineTestCase, frame


class EngineDecisionTests(EngineTestCase):
    async def test_decision_step_done_skips_second_planner_turn(self):
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna",
            "decision_model": "openai:gpt-6-luna",
            "stt_model": "local:small",
        })
        plan_calls = 0

        async def plan(client, settings, prompt, jpeg):
            nonlocal plan_calls
            plan_calls += 1
            yield "click 10 20\n"
            self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"after-click")

        async def fake_ask(client, model, prompt, jpeg, questions, *, base_url=None,
                           prev_jpeg=None, timeout=10.0, on_usage=None):
            self.assertEqual(model, "openai:gpt-6-luna")
            self.assertEqual(jpeg, b"after-click")
            return {"step_done": DecisionAnswer(True, 0.95)}

        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch("partyline.desktop_drive_decisions.ask_decisions", fake_ask):
            result = await self.session.run(text="submit the form")
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "done")
        self.assertEqual(plan_calls, 1)
        self.assertEqual([a["verb"] for a in result.actions], ["click"])

    async def test_no_pre_turn_decision_check_after_a_turn_without_actions(self):
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna",
            "decision_model": "openai:gpt-6-luna",
        })
        plan_calls = 0

        async def plan(client, settings, prompt, jpeg):
            nonlocal plan_calls
            plan_calls += 1
            if plan_calls == 1:
                yield "note the page is loading\n"
                self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"fresh")
            else:
                yield 'done "Planned turn 2"\n'

        ask = Mock(side_effect=AssertionError("a note-only turn must not trigger a decision check"))
        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch("partyline.desktop_drive_decisions.ask_decisions", ask):
            result = await self.session.run(text="wait for it")
        self.assertEqual((result.status, result.summary, plan_calls), ("done", "Planned turn 2", 2))
        ask.assert_not_called()

    async def test_pre_ack_frame_never_triggers_decision_completion(self):
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna",
            "decision_model": "openai:gpt-6-luna",
        })
        self.ack = None
        plan_calls = 0

        async def plan(client, settings, prompt, jpeg):
            nonlocal plan_calls
            plan_calls += 1
            if plan_calls == 1:
                yield "click 10 20\n"
            else:
                yield 'done "Planned turn 2"\n'

        ask = Mock(side_effect=AssertionError("pre-ACK frame must not trigger decision"))
        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch("partyline.desktop_drive_decisions.ask_decisions", ask):
            run = asyncio.create_task(self.session.run(text="click button"))
            await asyncio.wait_for(self.command.wait(), 1)
            # Frame seq=2 arrives BEFORE the command ACK, with no later post-ACK frame.
            self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"pre-ack")
            self.session.ack(Ack(**self.sent[-1], ok=True))
            result = await asyncio.wait_for(run, 2)
        self.assertTrue(result.ok)
        self.assertEqual(result.summary, "Planned turn 2")
        self.assertEqual(plan_calls, 2)
        ask.assert_not_called()

    async def test_decision_replan_drops_stale_queued_actions(self):
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna",
            "decision_model": "gemini:gemini-decision-2",
            "stt_model": "local:small",
        })
        seen_frames = []

        async def plan(client, settings, prompt, jpeg):
            seen_frames.append(jpeg)
            if len(seen_frames) == 1:
                yield "click 10 10\n"
                self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"diverged")
                yield "click 20 20\nclick 30 30\n"
            else:
                yield 'done "Recovered"\n'

        async def fake_ask(client, model, prompt, jpeg, questions, *, base_url=None,
                           prev_jpeg=None, timeout=10.0, on_usage=None):
            self.assertEqual(model, "gemini:gemini-decision-2")
            self.assertEqual(jpeg, b"diverged")
            self.assertEqual([q.name for q in questions], ["step_done", "replan"])
            return {"step_done": DecisionAnswer(False, 0.9), "replan": DecisionAnswer(True, 0.92)}

        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch("partyline.desktop_drive_decisions.ask_decisions", fake_ask):
            result = await self.session.run(text="open dialog and confirm")
        self.assertTrue(result.ok)
        self.assertEqual(result.summary, "Recovered")
        self.assertEqual(seen_frames, [b"jpeg", b"diverged"])
        self.assertEqual(result.actions, [{"verb": "click", "args": {"x": 10, "y": 10, "button": "left"}}])

    async def test_local_heuristic_replans_when_screen_diverges_before_queued_click(self):
        def make_jpeg(rgb):
            buf = io.BytesIO()
            Image.new("RGB", (64, 36), rgb).save(buf, format="JPEG")
            return buf.getvalue()

        before = make_jpeg((240, 240, 240))
        after = make_jpeg((15, 15, 15))
        self.session.latest = None
        self.session.frame(decode_binary(frame(self.session.id, 1))[0], before)
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna",
            "decision_model": "local",
        })
        seen_frames = []

        async def plan(client, settings, prompt, jpeg):
            seen_frames.append(jpeg)
            if len(seen_frames) == 1:
                yield "click 10 10\n"
                self.session.frame(decode_binary(frame(self.session.id, 2))[0], after)
                yield "click 20 20\n"
            else:
                yield 'done "Replanned locally"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            result = await self.session.run(text="open dialog and confirm")
        self.assertTrue(result.ok)
        self.assertEqual(result.summary, "Replanned locally")
        self.assertEqual(seen_frames, [before, after])
        self.assertEqual(result.actions, [{"verb": "click", "args": {"x": 10, "y": 10, "button": "left"}}])

    async def test_local_heuristic_identical_corrupt_frames_keep_repeated_queued_click(self):
        self.session.latest = None
        self.session.frame(decode_binary(frame(self.session.id, 1))[0], b"corrupt")
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna",
            "decision_model": "local",
        })
        plan_calls = 0

        async def plan(client, settings, prompt, jpeg):
            nonlocal plan_calls
            plan_calls += 1
            yield "click 10 10\n"
            self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"corrupt")
            yield 'click 10 10\ndone "Kept both"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            result = await self.session.run(text="click twice")
        self.assertTrue(result.ok)
        self.assertEqual(result.summary, "Kept both")
        self.assertEqual(plan_calls, 1)
        self.assertEqual(len(result.actions), 2)

    async def test_decision_low_confidence_and_errors_fall_back_to_planner(self):
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna",
            "decision_model": "openai:gpt-6-luna",
            "stt_model": "local:small",
        })
        for side_effect in (
            lambda *a, **kw: {"step_done": DecisionAnswer(True, 0.45)},
            DecisionError("decision request timed out"),
            httpx.ReadTimeout("timeout"),
        ):
            self.session.latest = None
            self.session.frame(*decode_binary(frame(self.session.id, 1)))
            calls = [0]

            async def plan(client, settings, prompt, jpeg, calls=calls):
                calls[0] += 1
                if calls[0] == 1:
                    yield "click 5 5\n"
                    self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"next")
                else:
                    yield 'done "Fallback"\n'

            with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                    patch("partyline.desktop_drive_decisions.ask_decisions", side_effect=side_effect):
                result = await self.session.run(text="click button")
            self.assertTrue(result.ok)
            self.assertEqual(result.summary, "Fallback")
            self.assertEqual(calls[0], 2)
