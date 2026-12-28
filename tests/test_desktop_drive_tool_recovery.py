"""Invalid planner tool calls: tolerated spellings, privacy-safe reasons and bounded recovery."""

import json
import logging
import unittest
from unittest.mock import AsyncMock, patch

from partyline.desktop_drive_subgoal import SubGoal
from partyline.desktop_drive_tools import ToolCall, decode_plan_item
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
            ("click", {"coordinate": [950]}), ("click", {"coordinate": [950, "28"]}),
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
            ("click", {"x": secret, "y": 1}, "bad_coord"), ("click", {**xy, "button": secret}, "bad_button"),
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
