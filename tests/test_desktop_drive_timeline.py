"""What a normalized-coordinate planner sees on bounded sub-goals: its timeline and its screenshots."""

import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image

from partyline.desktop_drive_guard import REPEAT_TARGET_NUDGE, STEP_LIMIT, STEP_LIMIT_AGENT
from partyline.desktop_drive_protocol import decode_binary
from partyline.desktop_drive_settings import LOCAL_PLANNER_VLM_8B_MODEL
from partyline.desktop_drive_subgoal import SubGoal, planner_jpeg, stream_options
from partyline.desktop_drive_timeline import (
    FINAL_TURN_NUDGE, META_TURN_NUDGE, ZOOM_TURN_NUDGE, meta_turn_nudge)
from partyline.desktop_drive_tools import ToolCall
from tests.test_desktop_drive_engine import EngineTestCase, frame


class PlannerJpegTests(unittest.TestCase):
    def test_planner_jpeg_caps_rich_frames_and_unzoomed_frames_of_normalized_models(self):
        def jpeg(width, height):
            Image.new("RGB", (width, height), "navy").save(buf := io.BytesIO(), "JPEG")
            return buf.getvalue()

        large, full, small = jpeg(3840, 2160), jpeg(1920, 1080), jpeg(1280, 720)
        rich, zoom = {"elements": ["x"] * 10}, (b"crop", {})
        goal = SubGoal(controls=True)
        for name, bound, extra, active_zoom, nudge, normalized, size in (
            ("rich", goal, rich, None, None, True, (1024, 576)),
            ("rich native", goal, rich, None, None, False, (1280, 720)),
            ("nudge", goal, rich, None, "retry", True, (1280, 720)),
            ("few controls", goal, {}, None, None, True, (1280, 720)),
            ("voice", SubGoal(), {}, None, None, True, (1280, 720)),
            ("zoom", goal, rich, zoom, None, True, (3840, 2160)),
            ("nudge native", goal, rich, None, "retry", False, (3840, 2160)),
        ):
            with self.subTest(name):
                out = planner_jpeg(bound, extra, active_zoom, nudge, large, normalized=normalized)
                self.assertEqual(Image.open(io.BytesIO(out)).size, size)
        self.assertIs(planner_jpeg(goal, {}, None, None, small, normalized=True), small)
        self.assertIs(planner_jpeg(goal, rich, None, None, small), small)
        for source, normalized, size in ((full, False, (1280, 720)), (small, True, (1024, 576))):
            out = planner_jpeg(goal, rich, None, None, source, normalized=normalized)
            self.assertEqual(Image.open(io.BytesIO(out)).size, size)


class MetaTurnTests(EngineTestCase):
    async def drive(self, *turns, goal):
        """Run one directive; each turn is one planner item, the last one repeating."""
        prompts = []

        async def plan(_c, _s, prompt, _j, **_kw):
            prompts.append(json.loads(prompt))
            yield turns[min(len(prompts), len(turns)) - 1]

        still = AsyncMock(return_value=self.session.latest)
        with patch.object(self.session, "frame_for_turn", still), \
                patch("partyline.desktop_drive_loop.stream_plan", plan):
            result = await self.session.run(text="read the table", goal=goal)
        return result, [p.get("continuation_nudge") for p in prompts]

    async def test_two_note_turns_warn_before_the_third_ends_the_directive(self):
        note, done = ToolCall("note", {"text": "row"}), ToolCall("done", {"text": "all rows"})
        click = ToolCall("click", {"x": 5, "y": 5})
        bounded, voice = SubGoal(controls=True, skip_step_eval=True), SubGoal(skip_step_eval=True)
        for turns, goal, ok, summary, nudges in (
            ((note, note, done), bounded, True, "all rows", [None, None, META_TURN_NUDGE]),
            ((note, note, note), bounded, False, STEP_LIMIT_AGENT, [None, None, META_TURN_NUDGE]),
            ((note, note, click, note, done), bounded, True, "all rows",
             [None, None, META_TURN_NUDGE, None, None]),
            ((note, note, note), voice, False, STEP_LIMIT, [None, None, None]),
        ):
            with self.subTest(turns=[t.name for t in turns], controls=goal.controls):
                result, seen = await self.drive(*turns, goal=goal)
                self.assertEqual((result.ok, result.summary, seen), (ok, summary, nudges))

    async def test_zoom_only_turn_nudges_immediately_on_bounded_goals(self):
        zoom, done = ToolCall("zoom", {"x": 50, "y": 25}), ToolCall("done", {"text": "42"})
        bounded, voice = SubGoal(controls=True, skip_step_eval=True), SubGoal(skip_step_eval=True)
        self.assertIsNone(meta_turn_nudge(bounded, 2))
        self.assertEqual(meta_turn_nudge(bounded, 1), META_TURN_NUDGE)
        self.assertEqual(meta_turn_nudge(bounded, 2, zoomed=True), ZOOM_TURN_NUDGE)
        self.assertIsNone(meta_turn_nudge(voice, 2, zoomed=True))
        crop = (b"crop", {"x": 0, "y": 0, "width": 9, "height": 9})
        with patch("partyline.desktop_drive_tools.crop_roi_jpeg", return_value=crop) as crop_spy:
            for turns, goal, ok, summary, nudges in (
                ((zoom, done), bounded, True, "42", [None, ZOOM_TURN_NUDGE]),
                ((zoom, zoom, zoom), bounded, False, STEP_LIMIT_AGENT,
                 [None, ZOOM_TURN_NUDGE, ZOOM_TURN_NUDGE]),
                ((zoom, zoom, zoom), voice, False, STEP_LIMIT, [None, None, None]),
            ):
                with self.subTest(turns=[t.name for t in turns], controls=goal.controls):
                    result, seen = await self.drive(*turns, goal=goal)
                    self.assertEqual((result.ok, result.summary, seen), (ok, summary, nudges))
            crop_spy.reset_mock()
            prompts = []

            async def plan(_c, _s, prompt, _j, **_kw):
                prompts.append(json.loads(prompt))
                if len(prompts) == 1:
                    yield ToolCall("zoom", {"x": 10, "y": 10})
                    yield ToolCall("zoom", {"x": 80, "y": 40})
                else:
                    yield done

            still = AsyncMock(return_value=self.session.latest)
            with patch.object(self.session, "frame_for_turn", still), \
                    patch("partyline.desktop_drive_loop.stream_plan", plan):
                result = await self.session.run(text="read the value", goal=bounded)
            self.assertTrue(result.ok, result.summary)
            self.assertEqual(crop_spy.call_count, 1)
            self.assertEqual(prompts[1].get("continuation_nudge"), ZOOM_TURN_NUDGE)

    async def test_last_turn_asks_a_bounded_goal_to_finish_unless_it_has_another_nudge(self):
        click, other = ToolCall("click", {"x": 5, "y": 5}), ToolCall("click", {"x": 90, "y": 45})
        broken = ToolCall("click", {"x": "left"})
        for name, turns, limit, controls, last in (
            ("last turn", (click, other), 2, True, FINAL_TURN_NUDGE),
            ("only turn", (click,), 1, True, None),
            ("repeat nudge", (click,), 3, True, REPEAT_TARGET_NUDGE),
            ("voice", (click, other), 2, False, None),
        ):
            with self.subTest(name):
                goal = SubGoal(controls=controls, skip_step_eval=True, max_turns=limit)
                _, seen = await self.drive(*turns, goal=goal)
                self.assertEqual(seen, [None] * (limit - 1) + [last])
        _, seen = await self.drive(broken, goal=SubGoal(controls=True, skip_step_eval=True, max_turns=2))
        self.assertTrue(seen[1])
        self.assertNotIn(FINAL_TURN_NUDGE, seen[1])

    def test_guidance_asks_for_one_note_per_screen_and_a_prompt_finish(self):
        settings = SimpleNamespace(planner_model="openai:any")
        prompt = " ".join(stream_options(settings, SubGoal(controls=True), False)["system_prompt"].split())
        for phrase in ("all needed values from one screen in a single note(...)", "one note per table row",
                       "as soon as the final click or step is in completed_so_far",
                       "batched with that final click in one turn"):
            self.assertIn(phrase, prompt)


class NormalizedTimelineTests(EngineTestCase):
    async def test_timeline_is_normalized_and_replaces_native_actions_in_the_prompt(self):
        meta, jpeg = decode_binary(frame(self.session.id, 1))
        self.session.latest = (SimpleNamespace(**{**vars(meta), "width": 1920, "height": 1080}), jpeg)
        self.session.hub.realtime_supervisor = None
        prompts = []

        async def plan(_c, _s, prompt, _j, **_kw):
            prompts.append(json.loads(prompt))
            if len(prompts) > 1:
                yield 'done "ok"\n'
                return
            yield ToolCall("click", {"x": 950, "y": 28})
            yield ToolCall("note", {"text": "menu open"})
            yield ToolCall("drag", {"x1": 101, "y1": 203, "x2": 951, "y2": 807})
            yield ToolCall("double_click", {"x": 333, "y": 667})

        ran = ["1. click(950,28)", "2. note: menu open", "3. drag(101,203,951,807)",
               "4. double_click(333,667)"]
        for goal in (SubGoal(controls=True, skip_step_eval=True), SubGoal(skip_step_eval=True)):
            with self.subTest(controls=goal.controls):
                prompts.clear()
                self.session.db.get_setting.return_value = json.dumps(
                    {"planner_model": LOCAL_PLANNER_VLM_8B_MODEL, "decision_model": "local"})
                still = AsyncMock(return_value=self.session.latest)
                with patch.object(self.session, "frame_for_turn", still), \
                        patch("partyline.desktop_drive_loop.stream_plan", plan):
                    res = await self.session.run(text="go", goal=goal)
                self.assertTrue(res.ok, res.summary)
                self.assertEqual(res.actions[0]["args"], {"x": 1824, "y": 30, "button": "left"})
                self.assertEqual(len(res.actions), 3)
                if goal.controls:
                    self.assertEqual((prompts[1]["actions"], prompts[1]["completed_so_far"]), ([], ran))
                else:
                    self.assertEqual(prompts[1]["actions"], res.actions)
                    self.assertNotIn("completed_so_far", prompts[1])

    async def test_motor_actions_reach_the_resumed_planner_normalized_to_their_own_frames(self):
        self.session.device["capabilities"] = ("drive_realtime_input",)
        self.session.hub.realtime_supervisor = None
        self.session.db.get_setting.return_value = json.dumps(
            {"planner_model": LOCAL_PLANNER_VLM_8B_MODEL, "decision_model": "local"})
        first, jpeg = decode_binary(frame(self.session.id, 1))
        self.session.latest = (first, jpeg)  # 100x50
        prompts = []

        async def plan(_c, _s, prompt, _j, **_kw):
            prompts.append(json.loads(prompt))
            if len(prompts) == 1:
                yield ToolCall("click", {"x": 500, "y": 500})
                yield ToolCall("realtime_mode", {"enabled": True})
            else:
                yield 'done "ok"\n'

        ticks = [[ToolCall("click", {"x": 20, "y": 10}), ToolCall("key_burst", {"key": "w", "ms": 100})],
                 [ToolCall("click", {"x": 20, "y": 10}), ToolCall("exit_realtime_mode", {"reason": "over"})]]

        async def motor_plan(*_a, **_kw):
            for item in ticks.pop(0):
                yield item
            if ticks:  # the realtime capture profile delivers a frame of another size
                self.session.latest = (SimpleNamespace(**{**vars(first), "seq": 2, "width": 200}), jpeg)

        still = AsyncMock(return_value=self.session.latest)
        with patch.object(self.session, "frame_for_turn", still), \
                patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch("partyline.desktop_drive_motor.stream_plan", motor_plan):
            res = await self.session.run(text="go", goal=SubGoal(controls=True, skip_step_eval=True))
        self.assertTrue(res.ok, res.summary)
        self.assertEqual([a["args"] for a in res.actions if a["verb"] == "click"],
                         [{"x": 50, "y": 25, "button": "left"}] + [{"x": 20, "y": 10, "button": "left"}] * 2)
        self.assertEqual(prompts[1]["actions"], [])
        self.assertEqual(prompts[1]["completed_so_far"], [
            "1. click(500,500)", "2. realtime_mode(enabled=True)", "3. click(200,200)",
            "4. key_burst('w',ms=100)", "5. click(100,200)"])
