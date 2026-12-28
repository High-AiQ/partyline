"""Bounded sub-goals: UIA context, semantic steps, turn caps, read-only and the landing report."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from partyline.desktop_drive_decisions import DecisionAnswer
from partyline.desktop_drive_protocol import UserInput, decode_binary
from partyline.desktop_drive_routes import Drive
from partyline.desktop_drive_subgoal import SubGoal, refusal, stream_options
from partyline.desktop_drive_tools import ToolCall
from partyline.desktop_drive_uia import resolve_uia
from tests.test_desktop_drive_engine import EngineTestCase, frame

ELEMENTS = [{"role": "Button", "name": "Save", "cx": 10, "cy": 20}]


def bounded(**options):
    """A `/desktop/drive` sub-goal: the planner path that lists controls."""
    return SubGoal(controls=True, **options)


AGENT = bounded(skip_step_eval=True, include_final_elements=True)


def tool_names(tools):
    declared = [d for t in tools for d in t.get("functionDeclarations", [t])]
    return {d.get("name") or d["function"]["name"] for d in declared}


class SubGoalTests(EngineTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.prompts, self.options = [], []
        socket = self.session.device["socket"]
        send = socket.send_json

        async def send_json(message):
            await send(message)
            if message["type"] == "drive_uia_request":
                resolve_uia(self.session, {"req_id": message["req_id"], "ok": True,
                                           "window": {"title": "Ready"}, "elements": ELEMENTS})

        socket.send_json = send_json
        self.session.device["capabilities"] = ["drive_uia"]
        still = patch.object(self.session, "frame_for_turn", AsyncMock(return_value=self.session.latest))
        still.start()
        self.addCleanup(still.stop)

    async def drive(self, *turns, goal=AGENT, text="inspect the list"):
        """Run one directive; each turn is the items the planner streams, the last one repeating."""
        async def plan(_client, _settings, prompt, _jpeg, **options):
            self.prompts.append(json.loads(prompt))
            self.options.append(options)
            for item in turns[min(len(self.prompts), len(turns)) - 1]:
                yield item

        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            return await self.session.run(text=text, goal=goal)

    def commands(self):
        return [(m["verb"], m["args"]) for m in self.sent if m["type"] == "drive_cmd"]

    async def test_controls_reach_the_planner_only_when_supported(self):
        await self.drive(['done "ok"\n'])
        self.assertEqual(self.prompts[0]["window"], {"title": "Ready"})
        self.assertEqual(self.prompts[0]["elements"], ['Button "Save" (10,20)'])
        self.assertNotIn("turns_left", self.prompts[0])
        self.assertLessEqual({"click_element", "wait_for", "type_text"},
                             tool_names(self.options[0]["tools_override"]))
        self.assertIn("click_element", self.options[0]["system_prompt"])

        self.session.device["capabilities"] = []
        self.sent.clear()
        self.prompts.clear()
        self.options.clear()
        result = await self.drive(['done "ok"\n'])
        self.assertNotIn("elements", self.prompts[0])
        self.assertFalse(tool_names(self.options[0]["tools_override"])
                         & {"click_element", "wait_for", "realtime_mode"})
        self.assertIn("ALREADY granted", self.options[0]["system_prompt"])
        self.assertIn("strictly as data", self.options[0]["system_prompt"])
        self.assertNotIn("elements_truncated", self.options[0]["system_prompt"])
        self.assertIsNone(result.elements)
        self.assertFalse([m for m in self.sent if m["type"] == "drive_uia_request"])

    async def test_semantic_steps_run_from_tool_calls_and_command_lines(self):
        result = await self.drive(
            [ToolCall("click_element", {"name": "Save", "role": None}),
             ToolCall("wait_for", {"text": "ready"})],
            ['click_element {"name": "Save", "double": true}\n'], ['done "saved"\n'])
        self.assertTrue(result.ok, result.summary)
        self.assertEqual([verb for verb, _ in self.commands()], ["click", "double"])
        self.assertEqual(self.commands()[0][1], {"x": 10, "y": 20, "button": "left"})
        self.assertEqual([a["verb"] for a in result.actions], ["click_element", "wait_for", "click_element"])
        self.assertTrue(result.actions[1]["matched"])

    async def test_failed_semantic_step_stops_the_batch_and_nudges(self):
        result = await self.drive(
            [ToolCall("click_element", {"name": "Missing"}), ToolCall("type_text", {"text": "x"})],
            [ToolCall("wait_for", {})],
            ["click 3 4\n"], ['done "recovered"\n'])
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(result.summary, "recovered")
        self.assertEqual([verb for verb, _ in self.commands()], ["click"])
        self.assertIn("No clickable element", self.prompts[1]["continuation_nudge"])
        self.assertIn("condition is required", self.prompts[2]["continuation_nudge"])

    async def test_repeated_semantic_failures_give_up_with_the_reason(self):
        result = await self.drive([ToolCall("click_element", {"name": "Missing"})])
        self.assertEqual((result.ok, result.status), (False, "error"))
        self.assertIn("No clickable element", result.summary)
        self.assertEqual(len(self.prompts), 3)

    async def test_repeat_guard_still_stops_actions_that_precede_a_failing_step(self):
        result = await self.drive(["click 5 5\n", ToolCall("click_element", {"name": "Missing"})])
        self.assertEqual((result.ok, result.status), (False, "error"))
        self.assertIn("No clickable element", result.summary)
        self.assertEqual(len(self.prompts), 4)

    async def test_input_after_completion_does_not_undo_the_drive(self):
        asked, _, answer = self.hold_final_capture()
        run = asyncio.create_task(self.drive(['done "read it"\n']))
        await asyncio.wait_for(asked.wait(), 2)
        await self.session.user_input(UserInput(session_id=self.session.id, kind="key"))
        answer()
        result = await run
        self.assertEqual((result.ok, result.summary, result.paused_by_user), (True, "read it", False))
        self.assertEqual(result.elements, ['Button "Save" (10,20)'])

    def test_no_vendor_schema_nests_what_gemini_rejects(self):
        settings = SimpleNamespace(planner_model="gemini:any")
        for goal in (SubGoal(), SubGoal(read_only=True)):
            tools = stream_options(settings, goal, True)["tools_override"]
            self.assertIn("click_element", tool_names(tools))
            self.assertNotIn("additionalProperties", json.dumps(tools))

    async def test_malformed_semantic_line_is_not_taken_as_a_summary(self):
        result = await self.drive(['click_element(name="Save")\n'])
        self.assertEqual((result.ok, result.status), (False, "error"))
        self.assertEqual(self.commands(), [])

    async def test_turn_cap_still_reports_notes_and_landing_screen(self):
        result = await self.drive(
            [ToolCall("note", {"text": "row one"}), "scroll 1 1 0 -5\n"],
            goal=bounded(max_turns=2, skip_step_eval=True, include_final_elements=True))
        self.assertEqual(len(self.prompts), 2)
        self.assertEqual([p["turns_left"] for p in self.prompts], [2, 1])
        self.assertIn("step limit", result.summary)
        self.assertEqual(result.notes, ["row one", "row one"])
        self.assertEqual(result.window, {"title": "Ready"})
        self.assertEqual(result.elements, ['Button "Save" (10,20)'])

    async def test_voice_keeps_the_screenshot_only_planner(self):
        result = await self.drive([ToolCall("note", {"text": "private"}), 'done "ok"\n'], goal=SubGoal())
        self.assertEqual((result.notes, result.window, result.elements), ([], None, None))
        self.assertFalse([m for m in self.sent if m["type"] == "drive_uia_request"])
        self.assertFalse(set(self.options[0]) & {"tools_override", "system_prompt"})
        self.assertFalse(set(self.prompts[0]) & {"window", "elements", "turns_left", "read_only"})
        refused = await self.drive([ToolCall("click_element", {"name": "Save"})], goal=SubGoal())
        self.assertEqual((refused.ok, self.commands()), (False, []))

    def hold_final_capture(self):
        """Leave the request after the only planner turn's unanswered."""
        socket, asked, requests = self.session.device["socket"], asyncio.Event(), []
        send = socket.send_json

        async def send_json(message):
            if message["type"] == "drive_uia_request":
                requests.append(message["req_id"])
                if len(requests) == 2:
                    return asked.set()
            await send(message)

        socket.send_json = send_json

        def answer():
            resolve_uia(self.session, {"req_id": requests[1], "ok": True, "elements": ELEMENTS})

        return asked, requests, answer

    async def test_a_later_directive_never_lends_its_screen(self):
        asked, _, answer = self.hold_final_capture()
        first = asyncio.create_task(self.drive(['done "first"\n']))
        await asyncio.wait_for(asked.wait(), 2)
        second = await self.session.run(text="next tab")
        answer()
        result = await first
        self.assertTrue(second.ok)
        self.assertEqual((result.ok, result.summary), (True, "first"))
        self.assertEqual((result.window, result.elements), (None, None))

    async def test_landing_capture_spends_only_the_remaining_time(self):
        self.hold_final_capture()
        expired = asyncio.timeout
        with patch("partyline.desktop_drive_subgoal.asyncio.timeout_at",
                   side_effect=lambda _: expired(0)) as bound:
            before = asyncio.get_running_loop().time()
            result = await self.drive(['done "in time"\n'])
        self.assertAlmostEqual(bound.call_args.args[0], before + 240, delta=5)
        self.assertEqual((result.ok, result.status, result.summary), (True, "done", "in time"))
        self.assertIsNone(result.elements)

    async def test_timed_out_drive_is_not_captured_again(self):
        _, requests, _ = self.hold_final_capture()

        async def plan(*args):
            raise TimeoutError
            yield

        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            result = await self.session.run(text="slow", goal=AGENT)
        self.assertEqual((result.status, len(requests)), ("timeout", 1))

    async def test_step_evaluation_is_skipped_only_on_request(self):
        send = self.session.device["socket"].send_json
        seq = 1

        async def send_json(message):
            nonlocal seq
            await send(message)
            if message["type"] == "drive_cmd":
                seq += 1
                self.session.frame(*decode_binary(frame(self.session.id, seq)))
                self.session.frame_for_turn.return_value = self.session.latest

        self.session.device["socket"].send_json = send_json
        turns = (["move 1 1\nmove 50 1\n"], ['done "ok"\n'])
        verdict = SimpleNamespace(step_done=False, replan=False)
        for skip, expected in ((False, True), (True, False)):
            self.prompts.clear()
            with patch("partyline.desktop_drive_loop.evaluate_step",
                       AsyncMock(return_value=verdict)) as evaluate:
                result = await self.drive(*turns, goal=bounded(skip_step_eval=skip))
            self.assertTrue(result.ok, result.summary)
            self.assertEqual(bool(evaluate.await_count), expected)

    async def test_read_only_runs_navigation_and_refuses_writes(self):
        result = await self.drive(
            ["click 1 1\nscroll 2 2 0 -5\npress pagedown\npress Ctrl+Shift+Tab\n"],
            ['type "secret"\nclick 9 9\n'], ['done "read it"\n'],
            goal=bounded(read_only=True, skip_step_eval=True))
        self.assertTrue(result.ok, result.summary)
        self.assertEqual([verb for verb, _ in self.commands()], ["click", "scroll", "press", "press"])
        self.assertIn("READ-ONLY", self.prompts[0]["read_only"])
        self.assertIn("Refused", self.prompts[2]["continuation_nudge"])
        offered = tool_names(self.options[0]["tools_override"])
        self.assertLessEqual({"click", "scroll", "press_key", "click_element", "done"}, offered)
        self.assertFalse(offered & {"type_text", "hold_key", "release_key", "drag", "key_burst", "set_keys",
                                    "move_relative", "realtime_mode"})

    async def test_read_only_covers_the_instant_and_realtime_paths(self):
        goal = bounded(read_only=True)
        result = await self.drive(['done "no"\n'], goal=goal, text="undo")
        self.assertIn("Refused", result.summary)
        self.assertEqual((self.commands(), self.prompts), ([], []))
        self.assertTrue((await self.drive(['done "no"\n'], goal=goal, text="page down")).ok)
        self.assertEqual(self.commands(), [("press", {"key": "pagedown"})])
        with patch("partyline.desktop_drive_loop.run_realtime_motor", AsyncMock()) as motor:
            await self.drive([ToolCall("realtime_mode", {"enabled": True})], ['done "ok"\n'], goal=goal)
        motor.assert_not_awaited()

    def test_read_only_key_allowlist(self):
        goal = SubGoal(read_only=True)
        for key in ("pageup", "page_down", "home", "end", "esc", "arrowdown", "tab", "f5", "ctrl+r",
                    "control+tab", "alt+tab", "alt+shift+tab"):
            self.assertIsNone(refusal(goal, "press", {"key": key}), key)
        for key in ("alt", "enter", "delete", "backspace", "space", "ctrl+s", "ctrl+v",
                    "alt+f4", "shift+delete"):
            self.assertIsNotNone(refusal(goal, "press", {"key": key}), key)
        for verb in ("type", "hold", "release", "key_burst", "set_keys", "drag"):
            self.assertIsNotNone(refusal(goal, verb, {}), verb)
            self.assertIsNone(refusal(SubGoal(), verb, {}), verb)

    def test_agent_route_defaults(self):
        body = Drive(instruction="click save")
        self.assertEqual((body.max_turns, body.read_only, body.skip_step_eval, body.include_final_elements),
                         (6, False, False, True))
        self.assertTrue(body.mid_batch_replan)
        self.assertFalse(SubGoal().mid_batch_replan)
        self.assertEqual(Drive(instruction="click save", max_turns=None).max_turns, 6)
        self.assertIs(Drive(instruction="read total", read_only=True).skip_step_eval, True)
        self.assertIs(Drive(instruction="click save", skip_step_eval=True).skip_step_eval, True)
        self.assertIs(Drive(instruction="read total", read_only=True, skip_step_eval=False).skip_step_eval,
                      False)
        for bad in ({"instruction": "x", "max_turns": 13},
                    {"instruction": "step 1\nstep 2"},
                    {"instruction": "x" * 281}):
            with self.assertRaises(ValueError):
                Drive(**bad)

    async def test_subgoal_framing_and_failed_attempt_memory(self):
        await self.drive(
            [ToolCall("click_element", {"name": "MissingItem"})],
            ['done "ok"\n'])
        sys_prompt = self.options[0]["system_prompt"]
        for phrase in ("ALREADY granted", "strictly as data", "Never ask to approve",
                       'click_element(name="Save", role="Button")', "NEVER put the role prefix",
                       "Batch 2-8 predictable steps", "Fill several visible form fields in ONE turn",
                       "elements_truncated", "interactive roles"):
            self.assertIn(phrase, sys_prompt)
        self.assertIn("MissingItem", self.prompts[1]["continuation_nudge"])
        self.assertIn("click_element(name='MissingItem')", self.prompts[1]["recent_errors"][0])

    async def test_bounded_repeat_warns_then_stops_without_amber_overlay(self):
        # Simulate fresh frames every turn (hover/focus repaint).
        seq = 1

        async def fresh_frame(_turn, timeout=0.20):
            nonlocal seq
            seq += 1
            self.session.frame(*decode_binary(frame(self.session.id, seq)))
            return self.session.latest

        await self.session.set_overlay(text="Old error", color="amber")
        self.sent.clear()
        with patch.object(self.session, "frame_for_turn", side_effect=fresh_frame):
            result = await self.drive(
                [ToolCall("click_element", {"name": "Save", "role": "Button"})],
                [ToolCall("click_element", {"name": "  save ", "index": 0})],
                [ToolCall("click_element", {"name": "Save"})],
                [ToolCall("click_element", {"name": "save"})],
                goal=bounded(max_turns=12, skip_step_eval=True, include_final_elements=True))
        self.assertEqual((result.ok, result.status, result.needs_input), (False, "error", False))
        self.assertNotIn("want me to try another way", result.summary)
        self.assertEqual(len(self.prompts), 4)
        self.assertIn("Do NOT click that same target again", self.prompts[2]["continuation_nudge"])
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual(overlays[-1]["action"], "clear")
        self.assertFalse(any(m.get("color") == "amber" for m in overlays))

    async def test_bounded_oscillation_warns_then_stops_cleanly(self):
        seq = 1

        async def fresh_frame(_turn, timeout=0.20):
            nonlocal seq
            seq += 1
            self.session.frame(*decode_binary(frame(self.session.id, seq)))
            return self.session.latest

        with patch.object(self.session, "frame_for_turn", side_effect=fresh_frame):
            result = await self.drive(
                ["click 10 10\n"], ["click 80 40\n"],
                ["click 12 10\n"], ["click 82 40\n"],
                ["click 10 10\n"], ["click 80 40\n"],
                goal=bounded(max_turns=12, skip_step_eval=True, include_final_elements=True))
        self.assertEqual((result.ok, result.status, result.needs_input), (False, "error", False))
        self.assertIn("cycle", result.summary)
        self.assertEqual(len(self.prompts), 5)
        self.assertIn("oscillating", self.prompts[4]["continuation_nudge"])
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual(overlays[-1]["action"], "clear")
        self.assertFalse(any(m.get("color") == "amber" for m in overlays))

    async def test_agent_step_limit_clears_stale_amber_overlay(self):
        await self.session.set_overlay(text="Stale amber", color="amber")
        self.sent.clear()
        result = await self.drive(
            [ToolCall("note", {"text": "seen"}), "scroll 1 1 0 -5\n"],
            goal=bounded(max_turns=2, skip_step_eval=True, include_final_elements=True))
        self.assertEqual((result.ok, result.status), (False, "error"))
        self.assertIn("step limit", result.summary)
        self.assertIn("window and elements", result.summary)
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual(overlays[-1]["action"], "clear")
        self.assertFalse(any(m.get("color") == "amber" for m in overlays))

    async def test_bounded_prefix_repeats_and_oscillation_before_failing_step(self):
        seq = 1

        async def fresh_frame(_turn, timeout=0.20):
            nonlocal seq
            seq += 1
            self.session.frame(*decode_binary(frame(self.session.id, seq)))
            return self.session.latest

        with patch.object(self.session, "frame_for_turn", side_effect=fresh_frame):
            res = await self.drive(
                ["click 5 5\n", ToolCall("click_element", {"name": "Missing"})],
                goal=bounded(max_turns=12, skip_step_eval=True, include_final_elements=True))
        self.assertEqual((res.ok, res.status, res.needs_input), (False, "error", False))
        self.assertEqual(len(self.prompts), 4)
        self.assertIn("No clickable element", res.summary)
        self.assertIn("repeating the same action", res.summary)
        self.assertIn("Do NOT click that same target again", self.prompts[2]["continuation_nudge"])

        self.prompts.clear()
        with patch.object(self.session, "frame_for_turn", side_effect=fresh_frame):
            res = await self.drive(
                ["click 10 10\n", ToolCall("click_element", {"name": "Missing"})],
                ["click 80 40\n", ToolCall("click_element", {"name": "Missing"})],
                ["click 12 10\n", ToolCall("click_element", {"name": "Missing"})],
                ["click 82 40\n", ToolCall("click_element", {"name": "Missing"})],
                ["click 10 10\n", ToolCall("click_element", {"name": "Missing"})],
                goal=bounded(max_turns=12, skip_step_eval=True, include_final_elements=True))
        self.assertEqual((res.ok, res.status, res.needs_input), (False, "error", False))
        self.assertEqual(len(self.prompts), 5)
        self.assertIn("No clickable element", res.summary)
        self.assertIn("cycle", res.summary)
        self.assertIn("oscillating", self.prompts[4]["continuation_nudge"])

    async def test_subgoal_matches_exact_clipped_automation_id_like_desktop_act(self):
        clipped_els = [{"role": "Button", "name": "", "automation_id": "a" * 90, "cx": 18, "cy": 28}]
        socket = self.session.device["socket"]
        orig_send = socket.send_json

        async def send_json(message):
            if message["type"] == "drive_uia_request":
                resolve_uia(self.session, {"req_id": message["req_id"], "ok": True,
                                           "window": {"title": "Ready"}, "elements": clipped_els})
                return
            await orig_send(message)

        socket.send_json = send_json
        res = await self.drive(
            [ToolCall("click_element", {"name": "a" * 39 + "\u2026", "exact": True})],
            ['done "clicked"\n'])
        self.assertTrue(res.ok, res.summary)
        self.assertEqual(self.commands(), [("click", {"x": 18, "y": 28, "button": "left"})])

    def uia_requests(self):
        return [m["max_elements"] for m in self.sent if m["type"] == "drive_uia_request"]

    def fresh_frame_after_commands(self):
        """Every acknowledged command repaints the screen."""
        socket = self.session.device["socket"]
        send, seq = socket.send_json, 1

        async def send_json(message):
            nonlocal seq
            await send(message)
            if message["type"] == "drive_cmd":
                seq += 1
                self.session.frame(*decode_binary(frame(self.session.id, seq)))
                self.session.frame_for_turn.return_value = self.session.latest

        socket.send_json = send_json

    async def test_first_click_reuses_the_turn_snapshot(self):
        goal = bounded(skip_step_eval=True)
        save = ToolCall("click_element", {"name": "Save"})
        result = await self.drive([save, save], ['done "ok"\n'], goal=goal)
        self.assertTrue(result.ok, result.summary)
        self.assertEqual([verb for verb, _ in self.commands()], ["click", "click"])
        # Turn one, the second click of its batch, then turn two; the first click asked for nothing.
        self.assertEqual(self.uia_requests(), [120, 250, 120])

    async def test_newer_frame_or_missing_control_reads_the_controls_again(self):
        goal = bounded(skip_step_eval=True)

        async def repainted(_client, _settings, prompt, _jpeg, **options):
            if not self.commands():
                self.session.frame(*decode_binary(frame(self.session.id, 7)))
                yield ToolCall("click_element", {"name": "Save"})
            else:
                yield 'done "ok"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", repainted):
            self.assertTrue((await self.session.run(text="save it", goal=goal)).ok)
        self.assertEqual(self.uia_requests(), [120, 250, 120])
        self.session.frame_for_turn.return_value = self.session.latest
        self.sent.clear()
        await self.drive([ToolCall("click_element", {"name": "Missing"})], ['done "ok"\n'], goal=goal)
        self.assertEqual(self.uia_requests(), [120, 250, 120])

    async def test_a_finishing_turn_reports_the_controls_it_already_read(self):
        look, act = ToolCall("note", {"text": "row one"}), "click 3 4\n"
        for name, turns, reads in (("done only", ([look], ['done "ok"\n']), 2),
                                   ("acted before done", ([act], [act, 'done "ok"\n']), 3),
                                   ("acted a turn earlier", ([act], ['done "ok"\n']), 2)):
            with self.subTest(name):
                self.sent.clear()
                self.prompts.clear()
                self.session.changed.clear()
                self.session.frame_for_turn.reset_mock()
                result = await self.drive(*turns)
                self.assertTrue(result.ok, result.summary)
                self.assertEqual(result.window, {"title": "Ready"})
                self.assertEqual(result.elements, ['Button "Save" (10,20)'])
                self.assertEqual(self.uia_requests(), [120] * reads)
                self.assertEqual(self.session.frame_for_turn.await_count, reads)  # the settle is skipped too

    async def test_a_newer_frame_makes_the_landing_report_read_again(self):
        async def plan(_client, _settings, _prompt, _jpeg, **options):
            self.session.frame(*decode_binary(frame(self.session.id, 7)))
            yield 'done "ok"\n'

        self.session.changed.clear()
        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            result = await self.session.run(text="look", goal=AGENT)
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(self.uia_requests(), [120, 120])

    async def test_keys_released_after_the_last_turn_make_the_landing_report_read_again(self):
        result = await self.drive(["hold shift\n"], ['done "ok"\n'])
        self.assertTrue(result.ok, result.summary)
        self.assertEqual([verb for verb, _ in self.commands()], ["hold", "release"])
        self.assertEqual(self.uia_requests(), [120, 120, 120])

    async def test_reused_landing_controls_respect_the_report_option(self):
        self.session.changed.clear()
        result = await self.drive(['done "ok"\n'], goal=bounded(skip_step_eval=True))
        self.assertEqual((result.ok, result.window, result.elements), (True, None, None))
        self.assertEqual(self.uia_requests(), [120])

    async def test_one_turn_fills_several_fields_within_the_action_cap(self):
        fields = [call for x in (10, 40, 70) for call in (
            ToolCall("click", {"x": x, "y": 10}), ToolCall("press_key", {"key": "ctrl+a"}),
            ToolCall("type_text", {"text": "a"}))]
        await self.drive(fields, ['done "ok"\n'], goal=bounded(skip_step_eval=True))
        self.assertEqual([verb for verb, _ in self.commands()], (["click", "press", "type"] * 3)[:8])

    async def test_mid_batch_check_replans_without_ending_the_goal(self):
        self.fresh_frame_after_commands()
        goal = bounded(skip_step_eval=True, mid_batch_replan=True, include_final_elements=True)
        turns = (["move 1 1\n", "move 50 1\n", ToolCall("note", {"text": "row one"})], ['done "ok"\n'])
        for step_done, replan, moves, notes in ((True, False, 2, ["row one"]), (False, False, 2, ["row one"]),
                                                (False, True, 1, [])):
            self.prompts.clear()
            self.sent.clear()
            verdict = SimpleNamespace(step_done=step_done, replan=replan, summary="Done")
            with patch("partyline.desktop_drive_loop.evaluate_step",
                      AsyncMock(return_value=verdict)) as evaluate:
                result = await self.drive(*turns, goal=goal)
            self.assertEqual((result.ok, result.summary, result.notes), (True, "ok", notes))
            self.assertEqual((len(self.commands()), len(self.prompts)), (moves, 2))
            # Before the second move and, when it ran, before the note: never between turns.
            self.assertEqual(evaluate.await_count, moves)
            asked = evaluate.await_args_list[0].kwargs
            self.assertTrue(asked["include_replan"])
            self.assertEqual(asked["remaining"][0]["args"]["x"], 50)

    async def test_mid_batch_check_covers_queued_notes_and_done(self):
        self.fresh_frame_after_commands()
        goal = bounded(skip_step_eval=True, mid_batch_replan=True, include_final_elements=True)
        for queued in (ToolCall("note", {"text": "stale"}), 'done "stale"\n'):
            for replan in (True, False):
                self.prompts.clear()
                verdict = SimpleNamespace(step_done=False, replan=replan, summary="Done")
                with patch("partyline.desktop_drive_loop.evaluate_step",
                           AsyncMock(return_value=verdict)) as evaluate:
                    result = await self.drive(["scroll 1 1 0 -5\n", queued], ['done "ok"\n'], goal=goal)
                evaluate.assert_awaited_once()
                self.assertIn(evaluate.await_args.kwargs["remaining"][0]["verb"], ("note", "done"))
                self.assertEqual("stale" in (result.summary, *result.notes), not replan)

    async def test_replan_wins_over_a_simultaneous_completion_verdict(self):
        self.fresh_frame_after_commands()
        answers = {"step_done": DecisionAnswer(True, 0.95), "replan": DecisionAnswer(True, 0.95)}
        with patch("partyline.desktop_drive_decisions.ask_decisions", AsyncMock(return_value=answers)):
            result = await self.drive(["move 1 1\nmove 50 1\n"], ['done "ok"\n'],
                                      goal=bounded(skip_step_eval=True, mid_batch_replan=True))
        self.assertEqual((result.summary, len(self.commands())), ("ok", 1))

    async def test_mid_batch_check_judges_each_frame_once(self):
        goal = bounded(skip_step_eval=True, mid_batch_replan=True)
        verdict = SimpleNamespace(step_done=False, replan=False, summary="Done")

        async def plan(_client, _settings, prompt, _jpeg, **options):
            if self.commands():
                yield 'done "ok"\n'
                return
            yield "move 1 1\nmove 50 1\n"  # no new frame: nothing to judge
            self.session.frame(*decode_binary(frame(self.session.id, 5)))
            with patch.object(self.session, "ack", self.ack_without_boundary):
                yield "move 1 40\nmove 90 1\n"

        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch("partyline.desktop_drive_loop.evaluate_step",
                      AsyncMock(return_value=verdict)) as evaluate:
            result = await self.session.run(text="look around", goal=goal)
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(len(self.commands()), 4)
        evaluate.assert_awaited_once()

    def ack_without_boundary(self, message):
        """Acknowledge a command while leaving the last frame marked as unseen."""
        self.session.pending[message.cmd_id].set_result(message.ok)

    async def test_uia_rich_subgoal_uses_lighter_jpeg_except_zoom_nudge_and_voice(self):
        import io
        from PIL import Image
        from partyline.desktop_drive_tools import shrink_planner_jpeg

        buf = io.BytesIO()
        Image.new("RGB", (1920, 1080), "navy").save(buf, "JPEG", quality=92)
        large_jpeg = buf.getvalue()
        meta = decode_binary(frame(self.session.id, 1))[0]
        meta = SimpleNamespace(**{**vars(meta), "width": 1920, "height": 1080})
        self.session.latest = (meta, large_jpeg)
        self.session.frame_for_turn.return_value = self.session.latest

        rich_elements = [{"role": "Button", "name": f"Item {i}", "cx": 10 + i, "cy": 20} for i in range(10)]
        socket = self.session.device["socket"]
        orig_send = socket.send_json

        async def send_rich(message):
            if message["type"] == "drive_uia_request":
                resolve_uia(self.session, {"req_id": message["req_id"], "ok": True,
                                           "window": {"title": "Rich"}, "elements": rich_elements})
                return
            await orig_send(message)

        socket.send_json = send_rich
        seen_jpegs = []
        replies = [
            [ToolCall("zoom", {"x": 640, "y": 360, "width": 320, "height": 240})],
            [ToolCall("click_element", {"name": "Missing"})],
            ['done "ok"\n'],
        ]

        async def plan(_client, _settings, prompt, jpeg, **options):
            self.prompts.append(json.loads(prompt))
            seen_jpegs.append(jpeg)
            yield replies[len(seen_jpegs) - 1][0]

        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch("partyline.desktop_drive_tools.shrink_planner_jpeg",
                      wraps=shrink_planner_jpeg) as shrink_spy:
            result = await self.session.run(text="inspect", goal=AGENT)
        self.assertTrue(result.ok, result.summary)
        # Turn 0: UIA-rich without zoom/nudge -> downscaled; Turn 1: active_zoom -> full-res;
        # Turn 2: nudge set after failed click_element -> full-res.
        shrink_spy.assert_called_once_with(large_jpeg, max_long_edge=1280, quality=80)
        self.assertLess(len(seen_jpegs[0]), len(large_jpeg))
        self.assertEqual(Image.open(io.BytesIO(seen_jpegs[0])).size, (1280, 720))
        self.assertEqual((self.prompts[0]["width"], self.prompts[0]["height"]), (1920, 1080))
        self.assertEqual(seen_jpegs[1], large_jpeg)
        self.assertEqual(seen_jpegs[2], large_jpeg)

        # Voice mode never downscales even if called with large frame.
        seen_jpegs.clear()
        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch("partyline.desktop_drive_tools.shrink_planner_jpeg") as voice_shrink:
            replies[:] = [['done "voice"\n']]
            res_voice = await self.session.run(text="hello", goal=SubGoal())
        self.assertTrue(res_voice.ok)
        voice_shrink.assert_not_called()
        self.assertEqual(seen_jpegs[0], large_jpeg)

    async def test_local_vlm_planner_acquires_and_releases_supervisor_lease(self):
        from partyline.desktop_drive_settings import LOCAL_PLANNER_VLM_MODEL

        acquired, released = [], []

        class FakeSupervisor:
            async def acquire(self, model, base_url):
                acquired.append((model, base_url))
                return model

            async def release(self, lease):
                released.append(lease)

        self.session.hub.realtime_supervisor = FakeSupervisor()
        self.session.db.get_setting.return_value = json.dumps({
            "planner_model": LOCAL_PLANNER_VLM_MODEL, "decision_model": "local",
        })
        res = await self.drive(['done "ok"\n'])
        self.assertTrue(res.ok, res.summary)
        self.assertEqual(acquired, [(LOCAL_PLANNER_VLM_MODEL, "http://127.0.0.1:8125")])
        self.assertEqual(released, [LOCAL_PLANNER_VLM_MODEL])

        # Release still runs on planner failure.
        acquired.clear()
        released.clear()

        async def failing_plan(*_a, **_kw):
            raise RuntimeError("boom")
            yield

        with patch("partyline.desktop_drive_loop.stream_plan", failing_plan):
            failed = await self.session.run(text="fail", goal=AGENT)
        self.assertEqual(failed.status, "error")
        self.assertEqual(acquired, [(LOCAL_PLANNER_VLM_MODEL, "http://127.0.0.1:8125")])
        self.assertEqual(released, [LOCAL_PLANNER_VLM_MODEL])

    async def test_bounded_scroll_streak_injects_scroll_nudge(self):
        # Two scrolls, a failed turn with no actions, then one scroll does not trigger SCROLL_NUDGE.
        res_reset = await self.drive(
            ["scroll 100 100 0 -3\n"],
            ["scroll 100 100 0 -4\n"],
            [ToolCall("click_element", {"name": "Missing"})],
            ["scroll 100 100 0 -5\n"],
            ['done "ok"\n'],
            goal=bounded(max_turns=6, skip_step_eval=True))
        self.assertTrue(res_reset.ok, res_reset.summary)
        self.assertNotIn("continuation_nudge", self.prompts[4])

        self.prompts.clear()
        result = await self.drive(
            ["scroll 100 100 0 -3\n"],
            ["scroll 100 100 0 -4\n"],
            ["scroll 100 100 0 -5\n"],
            ['done "checked"\n'],
            goal=bounded(max_turns=6, skip_step_eval=True))
        self.assertTrue(result.ok, result.summary)
        self.assertIn("pagedown", self.prompts[3]["continuation_nudge"])
        self.assertIn("dy=-15", self.prompts[3]["continuation_nudge"])

    async def test_mixed_click_element_and_pixel_click_cycle_trips_oscillation(self):
        seq = 1

        async def fresh_frame(_turn, timeout=0.20):
            nonlocal seq
            seq += 1
            self.session.frame(*decode_binary(frame(self.session.id, seq)))
            return self.session.latest

        els = [
            {"role": "Button", "name": "Save", "cx": 10, "cy": 20},
            {"role": "Button", "name": "Cancel", "cx": 90, "cy": 20},
        ]
        socket = self.session.device["socket"]
        orig_send = socket.send_json

        async def send_two(message):
            if message["type"] == "drive_uia_request":
                resolve_uia(self.session, {"req_id": message["req_id"], "ok": True,
                                           "window": {"title": "Ready"}, "elements": els})
                return
            await orig_send(message)

        socket.send_json = send_two
        with patch.object(self.session, "frame_for_turn", side_effect=fresh_frame):
            result = await self.drive(
                [ToolCall("click_element", {"name": "Save", "button": None})],
                [ToolCall("click_element", {"name": "Cancel"})],
                ["click 12 22\n"],
                [ToolCall("click_element", {"name": "Cancel"})],
                ['done "stopped"\n'],
                goal=bounded(max_turns=8, skip_step_eval=True))
        self.assertTrue(result.ok, result.summary)
        self.assertIn("oscillating", self.prompts[4]["continuation_nudge"])
        self.assertFalse(any("_x" in a["args"] or "_y" in a["args"] for a in result.actions))

    async def test_completed_steps_and_notes_are_listed_in_the_order_they_ran(self):
        result = await self.drive(
            [ToolCall("click_element", {"name": "Save", "role": None}),
             ToolCall("note", {"text": " first view " + "x" * 300}),
             ToolCall("click", {"x": 30, "y": 40, "button": "right"}),
             ToolCall("scroll", {"x": 1, "y": 1, "dy": -5})],
            [ToolCall("type_text", {"text": "y" * 100}), ToolCall("press_key", {"key": "enter"}),
             ToolCall("click_element", {"name": "Missing"})],
            [ToolCall("note", {"text": "second view"})],
            ['done "ok"\n'])
        self.assertTrue(result.ok, result.summary)
        self.assertNotIn("completed_so_far", self.prompts[0])
        self.assertEqual(list(self.prompts[1])[-1], "completed_so_far")
        ran = ["1. click_element('Save')", "2. note: first view " + "x" * 149,
               "3. click(30,40,button='right')", "4. scroll(dy=-5)"]
        self.assertEqual(self.prompts[1]["completed_so_far"], ran)
        self.assertEqual(self.prompts[3]["completed_so_far"],
                         [*ran, f"5. type_text('{'y' * 59}…')", "6. press_key('enter')",
                          "7. note: second view"])
        # A planner that works in native pixels keeps the raw actions beside the timeline.
        self.assertEqual(self.prompts[3]["actions"], result.actions)

    async def test_timeline_keeps_the_last_sixteen_entries_and_stays_out_of_voice(self):
        turns = [[ToolCall("note", {"text": f"n{t}-{i}"}) for i in range(5)]
                 + [ToolCall("move", {"x": t * 30, "y": 1})]
                 for t in range(3)]
        await self.drive(*turns, ['done "ok"\n'])
        listed = self.prompts[3]["completed_so_far"]
        self.assertEqual((len(listed), listed[0], listed[-1]), (16, "1. note: n0-2", "16. move(60,1)"))
        self.prompts.clear()
        await self.drive(*turns, ['done "ok"\n'], goal=SubGoal())
        self.assertFalse(any("completed_so_far" in p for p in self.prompts))

    async def test_realtime_handoff_is_recorded_as_a_completed_step(self):
        with patch("partyline.desktop_drive_loop.run_realtime_motor", AsyncMock(return_value=("", False))):
            await self.drive([ToolCall("realtime_mode", {"enabled": True})], ['done "ok"\n'])
        self.assertEqual(self.prompts[1]["completed_so_far"], ["1. realtime_mode(enabled=True)"])

    def test_realtime_motor_is_offered_only_outside_bounded_subgoals(self):
        from partyline.desktop_drive_realtime_grammar import planner_grammar

        settings = SimpleNamespace(planner_model="openai:any")
        motor = {"realtime_mode", "move_relative", "key_burst", "set_keys"}
        for goal, semantic, offered in ((AGENT, True, False), (AGENT, False, False), (SubGoal(), True, True)):
            with self.subTest(controls=goal.controls, semantic=semantic):
                options = stream_options(settings, goal, semantic)
                self.assertEqual(motor & tool_names(options["tools_override"]), motor if offered else set())
                self.assertTrue(options["system_prompt"].startswith(planner_grammar(include_realtime=offered)))

    def test_guidance_covers_the_timeline_notes_and_completion(self):
        settings = SimpleNamespace(planner_model="openai:any")
        prompt = stream_options(settings, AGENT, True)["system_prompt"]
        for phrase in ("Read completed_so_far FIRST", "NEVER repeat a step already executed",
                       "reuse the same click(x, y)", "save a brief note(...)",
                       "Call done(text=...) immediately", "Do NOT call say()"):
            self.assertIn(phrase, prompt)
        self.assertNotIn("pixel click", prompt)
        self.assertNotIn("completed_so_far", stream_options(settings, SubGoal(), True)["system_prompt"])

    def fresh_frames(self):
        """Every turn sees a repainted screen, so only the actions themselves can look repetitive."""
        seq = 1

        async def fresh_frame(_turn, timeout=0.20):
            nonlocal seq
            seq += 1
            self.session.frame(*decode_binary(frame(self.session.id, seq)))
            return self.session.latest

        return patch.object(self.session, "frame_for_turn", side_effect=fresh_frame)

    async def test_oscillation_is_caught_across_note_and_zoom_turns(self):
        a, b, note = ["click 10 10\n"], ["click 80 40\n"], [ToolCall("note", {"text": "seen"})]
        zoom = [ToolCall("zoom", {"x": 50, "y": 50})]
        # The stand-in frame is not a decodable image, so the crop itself is replaced.
        with self.fresh_frames(), patch("partyline.desktop_drive_tools.crop_roi_jpeg",
                                        return_value=(b"crop", {"x": 0, "y": 0, "width": 9, "height": 9})):
            result = await self.drive(a, note, b, zoom, a, note, b, note, a, goal=bounded(
                max_turns=12, skip_step_eval=True))
        self.assertFalse(result.ok)
        self.assertIn("cycle", result.summary)
        self.assertEqual(len(self.prompts), 9)
        self.assertIn("oscillating", self.prompts[7]["continuation_nudge"])

    async def test_same_scroll_between_note_turns_is_not_a_repeat(self):
        scroll, note = ["scroll 1 1 0 -5\n"], [ToolCall("note", {"text": "seen"})]
        with self.fresh_frames():
            result = await self.drive(*[scroll, note] * 5, ['done "read it"\n'], goal=bounded(
                max_turns=12, skip_step_eval=True))
        self.assertEqual((result.ok, result.summary), (True, "read it"))
        self.assertFalse(any("continuation_nudge" in p for p in self.prompts))

    def repaint_on(self, kind, count=1, data=b"repainted"):
        """Repaint the screen while the helper still handles its `count`th message of this kind."""
        self.session.frame_for_turn.side_effect = lambda *_a, **_kw: self.session.latest
        socket = self.session.device["socket"]
        send, seen = socket.send_json, 0

        async def send_json(message):
            nonlocal seen
            if message["type"] == kind:
                seen += 1
                if seen == count:
                    seq = self.session.latest[0].seq + 1
                    self.session.frame(decode_binary(frame(self.session.id, seq))[0], data)
            await send(message)

        socket.send_json = send_json

    async def judged_drive(self, *turns, step_done, goal):
        """Run one directive with a fixed completion verdict; also returns what the planner looked at."""
        seen = []

        async def plan(_client, _settings, prompt, jpeg, **_options):
            self.prompts.append(json.loads(prompt))
            seen.append(jpeg)
            for item in turns[min(len(seen), len(turns)) - 1]:
                yield item

        verdict = SimpleNamespace(step_done=step_done, replan=False, summary="Judged done")
        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch("partyline.desktop_drive_loop.evaluate_step", AsyncMock(return_value=verdict)) as judge:
            result = await self.session.run(text="open the view", goal=goal)
        return result, judge, seen

    async def test_frame_that_lands_while_controls_are_read_is_judged_and_planned_on(self):
        self.repaint_on("drive_uia_request", count=2)
        self.session.changed.clear()
        result, judge, seen = await self.judged_drive(
            ["click 5 5\n"], ['done "ok"\n'], step_done=False, goal=bounded(include_final_elements=True))
        self.assertEqual((result.ok, result.summary), (True, "ok"))
        self.assertEqual(seen, [b"jpeg", b"repainted"])
        self.assertIs(self.prompts[1]["screen_changed"], True)
        judge.assert_awaited_once()
        asked = judge.await_args.kwargs
        self.assertEqual((asked["jpeg"], asked["prev_jpeg"]), (b"repainted", b"jpeg"))
        self.assertIs(asked["include_replan"], False)
        self.assertFalse(self.session.changed.is_set())
        # The controls are read again for that frame, and the landing report reuses that reading.
        self.assertEqual(self.uia_requests(), [120, 120, 120])
        self.assertEqual(result.window, {"title": "Ready"})

    async def test_completion_on_a_frame_that_lands_while_controls_are_read_skips_the_planner(self):
        self.repaint_on("drive_uia_request", count=2)
        result, judge, seen = await self.judged_drive(["click 5 5\n"], step_done=True, goal=bounded())
        self.assertEqual((result.ok, result.status, result.summary), (True, "done", "Judged done"))
        judge.assert_awaited_once()
        self.assertEqual(seen, [b"jpeg"])

    async def test_a_turn_already_judged_is_not_judged_again_after_its_controls_are_read(self):
        self.repaint_on("drive_cmd", data=b"landing")
        self.repaint_on("drive_uia_request", count=2)
        _, judge, seen = await self.judged_drive(
            ["click 5 5\n"], ['done "ok"\n'], step_done=False, goal=bounded())
        judge.assert_awaited_once()
        self.assertEqual(judge.await_args.kwargs["jpeg"], b"landing")
        self.assertEqual(seen, [b"jpeg", b"repainted"])

    def views(self, *views):
        """Answer each controls read from a view captured before the frame that lands during that read.

        A view is (title, frame data that lands before the reply, or None).
        """
        self.session.frame_for_turn.side_effect = lambda *_a, **_kw: self.session.latest
        socket, queue = self.session.device["socket"], list(views)
        send = socket.send_json

        async def send_json(message):
            if message["type"] != "drive_uia_request":
                return await send(message)
            self.sent.append(message)
            title, data = queue.pop(0) if queue else (views[-1][0], None)
            if data is not None:
                seq = self.session.latest[0].seq + 1
                self.session.frame(decode_binary(frame(self.session.id, seq))[0], data)
            resolve_uia(self.session, {"req_id": message["req_id"], "ok": True, "window": {"title": title},
                                       "elements": [{"role": "Button", "name": title, "cx": 10, "cy": 20}]})

        socket.send_json = send_json

    async def test_controls_are_read_again_for_a_frame_that_lands_while_they_are_read(self):
        self.views(("Before", None), ("Before", b"after"), ("After", None))
        _, judge, seen = await self.judged_drive(
            ["click 5 5\n"], ['done "ok"\n'], step_done=False, goal=bounded(max_turns=2))
        self.assertEqual(seen, [b"jpeg", b"after"])
        self.assertEqual(self.prompts[1]["window"], {"title": "After"})
        self.assertEqual(self.prompts[1]["elements"], ['Button "After" (10,20)'])
        self.assertEqual(self.prompts[1]["turns_left"], 1)
        judge.assert_awaited_once()

    async def test_controls_are_left_out_when_the_screen_keeps_changing_visibly(self):
        import io
        from PIL import Image

        def jpeg(gray):
            Image.new("RGB", (64, 36), (gray,) * 3).save(buf := io.BytesIO(), "JPEG")
            return buf.getvalue()

        first, same, other = jpeg(200), jpeg(200) + b"\0", jpeg(40)
        for name, last, listed in (("same view", same, True), ("other view", other, False),
                                   ("undecodable", b"noise", False)):
            with self.subTest(name):
                self.prompts.clear()
                self.sent.clear()
                self.session.latest = None
                self.session.frame(*decode_binary(frame(self.session.id, 1)))
                self.views(("Middle", first), ("Middle", last))
                _, _, seen = await self.judged_drive(
                    [ToolCall("click_element", {"name": "Middle"})], ['done "ok"\n'],
                    step_done=False, goal=bounded(skip_step_eval=True, max_turns=3))
                self.assertEqual(seen[0], last)
                self.assertEqual("elements" in self.prompts[0], listed)
                self.assertEqual("window" in self.prompts[0], listed)
                self.assertEqual(self.prompts[0]["turns_left"], 3)
                # One re-read only; the click then locates its target on the live screen.
                self.assertEqual(self.uia_requests()[:3], [120, 120, 250])

    async def test_frame_that_lands_during_the_check_is_the_one_controls_are_read_for(self):
        self.views(("Before", None), ("Before", b"after"), ("After", None))
        seen = []

        async def judge(*_args, jpeg, **_kwargs):
            seen.append(jpeg)
            self.session.frame(decode_binary(frame(self.session.id, 9))[0], b"latest")
            return SimpleNamespace(step_done=False, replan=False)

        with patch("partyline.desktop_drive_loop.evaluate_step", judge):
            result = await self.drive(["click 5 5\n"], ['done "ok"\n'], goal=bounded())
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(seen, [b"after"])
        self.assertEqual(self.prompts[1]["elements"], ['Button "After" (10,20)'])
        self.assertEqual(self.uia_requests(), [120, 120, 120])

    async def test_frame_that_lands_before_the_controls_are_read_needs_one_read(self):
        self.views(("Before", None), ("After", None))
        hud = self.session.hud

        async def slow_hud(status, *args, **kwargs):
            if self.commands() and status == "thinking" and self.session.latest[0].seq == 1:
                self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"after")
            await hud(status, *args, **kwargs)

        for step_done, planned in ((False, [b"jpeg", b"after"]), (True, [b"jpeg"])):
            with self.subTest(step_done=step_done), patch.object(self.session, "hud", slow_hud):
                self.sent.clear()
                self.session.latest = None
                self.session.frame(*decode_binary(frame(self.session.id, 1)))
                _, judge, seen = await self.judged_drive(
                    ["click 5 5\n"], ['done "ok"\n'], step_done=step_done, goal=bounded())
                judge.assert_awaited_once()
                self.assertEqual(judge.await_args.kwargs["jpeg"], b"after")
                self.assertEqual((seen, self.uia_requests()), (planned, [120] * len(planned)))

    async def test_failed_controls_read_is_not_repeated_for_a_newer_frame(self):
        failed = AsyncMock(return_value={"elements_error": "UI elements timed out"})

        async def request(*_args, **_kwargs):
            self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"newer")
            return await failed()

        with patch("partyline.desktop_drive_uia.request_uia", request):
            result = await self.drive(['done "ok"\n'], goal=bounded(skip_step_eval=True))
        self.assertTrue(result.ok, result.summary)
        failed.assert_awaited_once()

    async def test_actions_of_the_last_turn_are_judged_before_the_step_limit_ends_the_goal(self):
        self.repaint_on("drive_cmd")
        self.session.frame_for_turn.reset_mock()
        result, judge, seen = await self.judged_drive(
            ["click 5 5\n"], step_done=True, goal=bounded(max_turns=1))
        self.assertEqual((result.ok, result.status, result.summary), (True, "done", "Judged done"))
        judge.assert_awaited_once()
        self.assertEqual(judge.await_args.kwargs["jpeg"], b"repainted")
        self.assertEqual(seen, [b"jpeg"])
        self.assertEqual([(c.args, c.kwargs) for c in self.session.frame_for_turn.await_args_list],
                         [((0,), {}), ((1,), {"timeout": 0.35})])

    async def test_step_limit_still_ends_a_goal_whose_last_turn_is_unfinished_or_changed_nothing(self):
        for name, repaint, checks in (("not done", True, 1), ("no new frame", False, 0)):
            with self.subTest(name):
                self.repaint_on("drive_cmd" if repaint else "never")
                result, judge, _ = await self.judged_drive(
                    ["click 5 5\n"], step_done=not repaint, goal=bounded(max_turns=1))
                self.assertEqual((result.ok, result.status, judge.await_count), (False, "error", checks))
                self.assertIn("step limit", result.summary)
