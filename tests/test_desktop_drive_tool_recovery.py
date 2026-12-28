"""Invalid planner tool calls: tolerated spellings, privacy-safe reasons and bounded recovery."""

import contextlib
import json
import logging
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from partyline.desktop_drive_problems import PlannerStreamError, StepProblem, invalid_tool_problem
from partyline.desktop_drive_subgoal import SubGoal, decode_plan_item as subgoal_decode, recover
from partyline.desktop_drive_tools import TOOL_SPECS, ToolCall, decode_plan_item
from tests.test_desktop_drive_engine import EngineTestCase

AGENT = SubGoal(controls=True, skip_step_eval=True, include_final_elements=True)


class ToolCallDecodingTests(unittest.TestCase):
    def test_vision_model_argument_idioms_become_plain_native_calls(self):
        log = logging.getLogger("test.tool_recovery")

        def dec(name, args, *, norm=True):
            return decode_plan_item("tool", ToolCall(name, args), 1920, 1080, None, used_tools=True,
                                    has_output=False, plain_lines=[], logger=log, normalized_coords=norm)

        at, click = {"x": 1824, "y": 30}, ("click", {"x": 1824, "y": 30, "button": "left"})
        xy = {"x": 950, "y": 28}
        cases = (
            ("click", {"coordinate": [950, 28]}, click),
            ("click", {"coordinate": [950, "28"]}, click),
            ("click", {"point": (950.0, 28)}, click),
            ("click", {"x": None, "y": None, "coordinate": [950, 28], "button": None}, click),
            ("click", {**xy, "double": False}, click),
            ("click", {**xy, "double": None}, click),
            ("click", {**xy, "description": "a control", "name": "n", "label": "l", "extra": None}, click),
            ("click", {**xy, "double": True}, ("double", at)),
            ("click", {"coordinate": [950, 28], "double": True, "button": "left"}, ("double", at)),
            ("click", {"coordinate": [950, 28], "double": True, "button": "right"}, ("double", at)),
            ("click", {"coordinate": [950, 28], "double": True, "button": "middle"}, ("double", at)),
            ("double_click", {"coordinate": [950, 28], "label": "l"}, ("double", at)),
            ("move", {"point": [950, 28]}, ("move", at)),
            ("scroll", {"coordinate": [950, 28], "dy": -5, "name": "list"},
             ("scroll", {**at, "dx": 0, "dy": -5})),
            ("zoom", {**xy, "width": None, "description": "d"},
             ("zoom", {**at, "width": 480, "height": 320})),
        )
        for name, args, expected in cases:
            with self.subTest(name=name, args=args):
                before = dict(args)
                self.assertEqual(dec(name, args), expected)
                self.assertEqual(args, before)
                if set(args) - {"x", "y", "button", "dy", "width"}:
                    with self.assertRaises(ValueError):
                        dec(name, args, norm=False)
        for name, args in (
            ("click", {"coordinate": [950]}), ("click", {"coordinate": [950, "center"]}),
            ("click", {"coordinate": [True, 28]}), ("click", {"point": [float("nan"), 28]}),
            ("click", {**xy, "coordinate": [1, 2]}), ("click", {**xy, "extra": 1}),
            ("click", {**xy, "name": 5}), ("click", {**xy, "double": "yes"}),
            ("click", {"x": 950, "name": "n"}),
            ("drag", {"coordinate": [950, 28]}),
        ):
            with self.subTest(rejected=name, args=args), self.assertRaises(ValueError):
                dec(name, args)

    def test_invalid_tool_call_logs_a_fixed_reason_without_content(self):
        secret, log = "PRIVATE_MARKER", logging.getLogger("partyline.desktop_drive_loop")
        xy = {"x": 1, "y": 1}
        for name, args, reason in (
            (secret, {}, "unknown_tool"), ("click", [secret], "bad_args"), ("click", {secret: 1}, "bad_keys"),
            ("click", {"x": secret, "y": 1}, "bad_coord_str"),
            ("click", {"x": None, "y": 1}, "bad_coord_null"),
            ("click", {"x": True, "y": 1}, "bad_coord_bool"),
            ("click", {"x": [1, 2], "y": 1}, "bad_coord_list"),
            ("click", {"x": 1, "y": float("nan")}, "bad_coord_nan"),
            ("click", {"x": {"k": secret}, "y": 1}, "bad_coord"),
            ("click", {**xy, "button": secret}, "bad_button"),
            ("press_key", {"key": f";{secret}"}, "bad_key"), ("wait", {"ms": secret}, "bad_wait"),
            ("wait", {"ms": 9000}, "bad_wait"), ("scroll", {**xy, "dy": secret}, "bad_scroll"),
            ("zoom", {**xy, "width": secret}, "bad_zoom"), ("say", {"text": [secret]}, "bad_text"),
            ("type_text", {"text": f"{secret}\ud800"}, "bad_text"),
            ("overlay", {"text": "t", "color": secret}, "bad_overlay"),
            ("set_keys", {"keys": secret}, "bad_args"),
        ):
            for norm in (False, True):
                with self.subTest(name=name, reason=reason, norm=norm), \
                        self.assertLogs(log, "WARNING") as logs, self.assertRaises(ValueError):
                    decode_plan_item("tool", ToolCall(name, args), 100, 100, None, used_tools=True,
                                     has_output=False, plain_lines=[], logger=log, normalized_coords=norm)
                shown = "<unknown>" if name == secret else name
                self.assertEqual([r.getMessage() for r in logs.records],
                                 [f"desktop drive invalid tool call name={shown} reason={reason}"])
                self.assertNotIn(secret, "\n".join(logs.output))

    def test_bad_coord_nudge_explains_plain_integer_format(self):
        log = logging.getLogger("partyline.desktop_drive_loop")
        norm_msg = invalid_tool_problem("click", TOOL_SPECS, "bad_coord_null", normalized=True)
        self.assertIn("plain integers in 0..1000", norm_msg)
        self.assertIn("e.g. click(x=500, y=300)", norm_msg)
        self.assertIn("click_element(name=...)", norm_msg)
        raw_msg = invalid_tool_problem("drag", TOOL_SPECS, "bad_coord_str", normalized=False)
        self.assertIn("plain integer pixels", raw_msg)
        self.assertNotIn("0..1000", raw_msg)
        with self.assertLogs(log, "WARNING") as logs:
            problem = subgoal_decode(
                "tool", ToolCall("click", {"x": "500", "y": None}), 1920, 1080, None,
                used_tools=True, has_output=False, plain_lines=[], logger=log, normalized_coords=True)
        self.assertIsInstance(problem, StepProblem)
        self.assertIn("plain integers in 0..1000", problem)
        self.assertIn("reason=bad_coord_null", "\n".join(logs.output))


class RecoveryNudgeTests(unittest.TestCase):
    def test_nudges_are_decisive_for_missing_controls_and_bad_indexes(self):
        def nudge(code):
            failed, text = recover(0, StepProblem("It failed.", code=code), False)
            self.assertEqual(failed, 1)
            self.assertTrue(text.startswith("It failed. The rest of that batch did not run."), text)
            return text

        missing, index = nudge("no_match"), nudge("out_of_range")
        for phrase in ("NOT in the UIA elements list", "Do NOT call click_element for that label again",
                       "call click(x, y)", "scroll or zoom"):
            self.assertIn(phrase, missing)
        self.assertNotIn("pixel", missing)
        for phrase in ("0-based", "matching that exact name", "without index (or with index=0)"):
            self.assertIn(phrase, index)
        for code in ("ambiguous", "invalid", "timeout"):
            self.assertIn("Do not retry the exact same failed call unchanged", nudge(code))
        self.assertIn("Do not retry the exact same", recover(0, "Refused in a read-only sub-goal.", False)[1])


class InvalidToolCallRecoveryTests(EngineTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.prompts = []
        still = patch.object(self.session, "frame_for_turn", AsyncMock(return_value=self.session.latest))
        still.start()
        self.addCleanup(still.stop)

    async def drive(self, *turns, goal=AGENT):
        """Run one directive; each turn is the items the planner streams, the last one repeating."""
        async def plan(_client, _settings, prompt, _jpeg, **_options):
            self.prompts.append(json.loads(prompt))
            for item in turns[min(len(self.prompts), len(turns)) - 1]:
                yield item

        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            return await self.session.run(text="inspect the list", goal=goal)

    def commands(self):
        return [(m["verb"], m["args"]) for m in self.sent if m["type"] == "drive_cmd"]

    async def test_invalid_tool_call_is_nudged_and_recovered(self):
        for bad, hint in (
            (ToolCall("click", {"target": "PRIVATE"}), "click requires {x, y, button?}"),
            (ToolCall("press_key", {}), "press_key requires {key}"),
            (ToolCall("PRIVATE", {}), "Unknown tool"),
        ):
            with self.subTest(tool=bad.name):
                self.prompts.clear()
                self.sent.clear()
                result = await self.drive([bad, ToolCall("type_text", {"text": "x"})],
                                          [ToolCall("click", {"x": 3, "y": 4})], ['done "recovered"\n'])
                self.assertEqual((result.ok, result.summary), (True, "recovered"))
                self.assertEqual(self.commands(), [("click", {"x": 3, "y": 4, "button": "left"})])
                nudge = self.prompts[1]["continuation_nudge"]
                self.assertIn(hint, nudge)
                self.assertEqual("click_element(name=...)" in nudge, bad.name == "click")
                self.assertIn(hint, self.prompts[1]["recent_errors"][0])
                self.assertNotIn("PRIVATE", nudge)

    async def test_invalid_tool_call_gives_up_after_three_turns(self):
        with self.assertLogs("partyline.desktop_drive_loop", "INFO") as logs:
            result = await self.drive([ToolCall("click", {"x": 1})])
        self.assertEqual((result.ok, result.status, len(self.prompts)), (False, "error", 3))
        self.assertIn("Invalid click tool arguments", result.summary)
        self.assertEqual(sum("problem=invalid" in line for line in logs.output), 3)

    async def test_voice_and_malformed_lines_still_fail_on_the_first_turn(self):
        for item, goal in ((ToolCall("click", {"x": 1}), SubGoal()), ("click 1 oops\n", SubGoal()),
                           ("click 1 oops\n", AGENT)):
            with self.subTest(item=item, controls=goal.controls):
                self.prompts.clear()
                result = await self.drive([item], ['done "no"\n'], goal=goal)
                self.assertEqual((result.ok, result.status, len(self.prompts)), (False, "error", 1))
                self.assertIn("could not be understood", result.summary)
        self.assertEqual(self.commands(), [])

    async def test_bounded_subgoal_recovers_from_stream_errors_and_stops_after_three(self):
        for exc, expected_reason in (
            (PlannerStreamError("SECRET_RAW_MODEL_OUTPUT", reason="bad_tool_args_json"),
             "bad_tool_args_json"),
            (PlannerStreamError("SECRET_RAW_MODEL_OUTPUT", reason="bad_finish_length"),
             "bad_finish_length"),
            (ValueError("planner turn too large"), "turn_too_large"),
        ):
            with self.subTest(reason=expected_reason):
                self.prompts.clear()
                self.sent.clear()
                turn = 0

                async def plan(_client, _settings, prompt, _jpeg, _exc=exc, **_options):
                    nonlocal turn
                    turn += 1
                    self.prompts.append(json.loads(prompt))
                    if turn == 1:
                        raise _exc
                    yield ToolCall("click", {"x": 3, "y": 4})
                    yield ToolCall("done", {"text": "recovered"})

                with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                        self.assertLogs("partyline.desktop_drive_loop", "INFO") as logs:
                    result = await self.session.run(text="inspect the list", goal=AGENT)
                self.assertEqual((result.ok, result.summary, len(self.prompts)), (True, "recovered", 2))
                joined = "\n".join(logs.output)
                self.assertIn(f"desktop drive stream error reason={expected_reason}", joined)
                self.assertIn("desktop drive turn=0 tools=[] actions=0 problem=invalid", joined)
                self.assertNotIn("SECRET_RAW_MODEL_OUTPUT", joined)
                self.assertIn("malformed or truncated tool call output",
                              self.prompts[1]["continuation_nudge"])

        # Three consecutive stream errors stop cleanly with the actionable non-settings message.
        calls = 0

        async def always_bad(*_args, **_options):
            nonlocal calls
            calls += 1
            raise PlannerStreamError("SECRET_PAYLOAD", reason="bad_tool_args_json")
            yield  # pragma: no cover

        with patch("partyline.desktop_drive_loop.stream_plan", always_bad), \
                self.assertLogs("partyline.desktop_drive_loop", "INFO") as logs:
            result = await self.session.run(text="inspect the list", goal=AGENT)
        self.assertEqual((result.ok, result.status, calls), (False, "error", 3))
        self.assertIn("malformed or truncated tool call output", result.summary)
        self.assertNotIn("Check the screen and planner settings.", result.summary)
        self.assertEqual(sum("problem=invalid" in line for line in logs.output), 3)
        self.assertNotIn("SECRET_PAYLOAD", "\n".join(logs.output))

    async def test_voice_mode_fails_on_turn_zero_stream_error_with_safe_warning(self):
        calls = 0

        async def bad_stream(*_args, **_options):
            nonlocal calls
            calls += 1
            raise PlannerStreamError("SECRET_VOICE_STREAM", reason="bad_finish_length")
            yield  # pragma: no cover

        with patch("partyline.desktop_drive_loop.stream_plan", bad_stream), \
                self.assertLogs("partyline.desktop_drive_loop", "WARNING") as logs:
            result = await self.session.run(text="describe the screen", goal=SubGoal())
        self.assertEqual((result.ok, result.status, calls), (False, "error", 1))
        self.assertEqual(
            result.summary,
            "Could not complete the directive. Check the screen and planner settings.",
        )
        joined = "\n".join(logs.output)
        self.assertIn("desktop drive error type=PlannerStreamError reason=bad_finish_length", joined)
        self.assertNotIn("SECRET_VOICE_STREAM", joined)

    async def test_stream_errors_after_distinct_clicks_still_stop_on_third_turn(self):
        turn = 0

        async def click_then_fail(*_args, **_options):
            nonlocal turn
            turn += 1
            yield ToolCall("click", {"x": turn * 10, "y": turn * 10})
            raise PlannerStreamError("SECRET_PARTIAL", reason="bad_tool_args_json")

        with patch("partyline.desktop_drive_loop.stream_plan", click_then_fail), \
                self.assertLogs("partyline.desktop_drive_loop", "INFO") as logs:
            result = await self.session.run(text="inspect the list", goal=AGENT)
        self.assertEqual((result.ok, result.status, turn), (False, "error", 3))
        self.assertIn("malformed or truncated tool call output", result.summary)
        self.assertEqual(sum("actions=1 problem=invalid" in line for line in logs.output), 3)
        self.assertNotIn("SECRET_PARTIAL", "\n".join(logs.output))

    async def test_execute_logs_privacy_safe_transport_and_unexpected_errors(self):
        @contextlib.asynccontextmanager
        async def no_lease(*_args, **_kw):
            yield

        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai-compatible:local",
            "planner_base_url": "https://secret.example.test/v1",
            "decision_model": "local",
        })
        with patch("partyline.desktop_drive_loop.supervisor_lease", no_lease):
            for exc in (httpx.ConnectError("SECRET_HOST"), httpx.RemoteProtocolError("SECRET_PROTO")):
                with self.subTest(exc=type(exc).__name__):
                    async def fail_transport(*_a, _exc=exc, **_kw):
                        raise _exc
                        yield  # pragma: no cover

                    with patch("partyline.desktop_drive_loop.stream_plan", fail_transport), \
                            self.assertLogs("partyline.desktop_drive_loop", "WARNING") as cm:
                        res = await self.session.run(text="check")
                    self.assertEqual((res.ok, res.status), (False, "error"))
                    self.assertEqual(
                        res.summary, f"Planner openai-compatible connection failed ({type(exc).__name__}).")
                    out = "\n".join(cm.output)
                    self.assertIn(f"desktop drive error type={type(exc).__name__} reason=transport", out)
                    self.assertNotIn("SECRET_", out)

            for exc, expected in (
                (RuntimeError("SECRET_RUNTIME"), "type=RuntimeError reason=unexpected"),
                (PlannerStreamError("SECRET_SSE", reason="bad_sse_json"),
                 "type=PlannerStreamError reason=bad_sse_json"),
            ):
                with self.subTest(exc=type(exc).__name__):
                    async def fail_any(*_a, _exc=exc, **_kw):
                        raise _exc
                        yield  # pragma: no cover

                    with patch("partyline.desktop_drive_loop.stream_plan", fail_any), \
                            self.assertLogs("partyline.desktop_drive_loop", "WARNING") as cm:
                        res = await self.session.run(text="check")
                    self.assertEqual((res.ok, res.status), (False, "error"))
                    self.assertIn(f"desktop drive error {expected}", "\n".join(cm.output))
                    self.assertNotIn("SECRET_", "\n".join(cm.output))
