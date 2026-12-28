import asyncio
import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from partyline import desktop_drive_motor as motor
from partyline.desktop_drive_loop import Result
from partyline.desktop_drive_protocol import decode_binary
from partyline.desktop_drive_uia import landed_context
from tests.test_desktop_drive_engine import EngineTestCase, packet
from tests.test_desktop_drive_openai_ws import FakeSocket, event

REAL_DECODE = motor._tools.decode_plan_item


def decode(kind, item, width, height, overlay, **kw):
    """Accept the realtime verbs even before the sibling tool schema lands."""
    verb, _, rest = item.partition(" ") if kind == "line" else ("", "", "")
    if kind == "line" and verb in (*motor.RT_VERBS, "realtime_mode"):
        return verb, json.loads(rest or "{}")
    return REAL_DECODE(kind, item, width, height, overlay, **kw)


class ScriptedPlanner:
    """Stands in for open_plan_stream; each call plays the next scripted reply."""

    def __init__(self, replies, hook=None, block_tail=False):
        self.replies, self.calls, self.hook, self.block_tail = list(replies), [], hook, block_tail

    def __call__(self, fn, client, settings, prompt, jpeg, **kw):
        self.calls.append({"prompt": json.loads(prompt), "jpeg": jpeg, **kw})
        reply = self.replies[min(len(self.calls), len(self.replies)) - 1]
        if self.hook:
            self.hook(len(self.calls))

        async def stream():
            yield reply
            if self.block_tail:
                await asyncio.Event().wait()  # a provider tail that never ends

        return stream()


class MotorTestCase(EngineTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.session.device["capabilities"] = ("drive_realtime_input",)
        self.session.task = asyncio.current_task()
        self.settings = SimpleNamespace(planner_model="fake:model")
        patcher = patch.object(motor._tools, "decode_plan_item", decode)
        patcher.start()
        self.addCleanup(patcher.stop)

    def planner(self, *replies, hook=None, block_tail=False):
        planner = ScriptedPlanner(replies, hook, block_tail)
        patcher = patch.object(motor._tools, "open_plan_stream", planner)
        patcher.start()
        self.addCleanup(patcher.stop)
        return planner

    def run_motor(self, **kw):
        return motor.run_realtime_motor(Mock(), self.session, self.settings, "play the game", Result(), **kw)

    def wire(self, kind):
        return [m for m in self.sent if m["type"] == kind]


class RealtimeMotorTests(MotorTestCase):
    async def test_text_exits_use_real_decoder(self):
        for reply in ('exit_realtime_mode {}', 'realtime_mode {"enabled": false}'):
            with self.subTest(reply=reply), patch.object(motor._tools, "decode_plan_item", REAL_DECODE):
                self.planner(reply)
                self.assertEqual(await self.run_motor(), (motor.RESUME_PLANNER, False))

    async def test_failed_tick_does_not_recount_previous_actions(self):
        out = io.BytesIO()
        Image.new("RGB", (32, 32), "black").save(out, format="JPEG")
        self.session.latest = (self.session.latest[0], out.getvalue())
        planner = self.planner('set_keys {"keys": ["up"]}', 'unparseable prose', 'exit_realtime_mode {}')
        with patch.object(motor._tools, "decode_plan_item", REAL_DECODE):
            await self.run_motor()
        self.assertEqual(planner.calls[1]["prompt"]["stagnant"], 1)
        self.assertEqual(planner.calls[2]["prompt"]["stagnant"], 0)
        self.assertEqual(planner.calls[2]["prompt"]["history"][-1]["a"], [])

    async def test_handoff_done_overlay_is_for_voice_only(self):
        from partyline.desktop_drive_subgoal import VOICE, SubGoal

        for goal, shown in ((SubGoal(controls=True, skip_step_eval=True), []), (VOICE, ["Finished"])):
            self.sent.clear()
            self.planner('realtime_mode {"enabled": true}\n', 'done "Finished"\n')
            result = await self.session.run(text="play the game", goal=goal)
            self.assertEqual((result.status, result.summary), ("done", "Finished"))
            self.assertEqual([m["text"] for m in self.wire("drive_overlay")], shown)

    async def test_explicit_motor_exit_returns_to_planner(self):
        from partyline.desktop_drive_tools import ToolCall

        self.planner(ToolCall("exit_realtime_mode", {"reason": "needs planning"}))
        self.assertEqual(await self.run_motor(), (motor.RESUME_PLANNER, False))

    async def test_multi_tick_run_keeps_keys_held_and_never_evaluates(self):
        planner = self.planner(
            'set_keys {"keys": ["w", "shift"]}',
            'move_relative {"dx": 12, "dy": -3}\nkey_burst {"key": "space", "ms": 40}',
            'done "Level cleared"',
        )
        held_at_tick = {}
        planner.hook = lambda n: held_at_tick.setdefault(n, sorted(self.session.held))
        with patch("partyline.desktop_drive_loop.evaluate_step", AsyncMock(side_effect=AssertionError)):
            summary, needs_input = await self.run_motor()
        self.assertEqual((summary, needs_input), ("Level cleared", False))
        self.assertEqual([c["fast"] for c in planner.calls], [True] * 3)
        self.assertEqual(planner.calls[0]["max_output_tokens"], 256)
        self.assertEqual(planner.calls[0]["system_prompt"], motor.REALTIME_GRAMMAR)
        self.assertIsNone(planner.calls[0]["zoom_jpeg"])
        # Held keys persist across ticks and are reported back to the planner.
        self.assertEqual(held_at_tick, {1: [], 2: ["shift", "w"], 3: ["shift", "w"]})
        self.assertEqual(planner.calls[1]["prompt"]["held"], ["shift", "w"])
        self.assertEqual(planner.calls[1]["prompt"]["last"], [["set_keys", {"keys": ["w", "shift"]}]])
        self.assertEqual([k for k in ("objective", "steer", "held", "last", "w", "h")
                          if k not in planner.calls[0]["prompt"]], [])
        verbs = [m["verb"] for m in self.wire("drive_cmd")]
        self.assertEqual(verbs[:3], ["set_keys", "move_relative", "key_burst"])
        # Only the finishing path releases the keys, after the last tick.
        self.assertEqual(sorted(verbs[3:]), ["release", "release"])
        self.assertEqual(self.session.held, set())

    async def test_capture_profile_switches_up_and_restores_precision(self):
        seen = {}
        self.planner('realtime_mode {"enabled": false}',
                     hook=lambda n: seen.update(active=self.session.realtime_active))
        self.assertFalse(self.session.realtime_active)
        self.assertEqual(await self.run_motor(), (motor.RESUME_PLANNER, False))
        self.assertTrue(seen["active"])
        self.assertFalse(self.session.realtime_active)
        configs = [(m["max_long_edge"], m["jpeg_quality"], m["min_change"], m["max_fps"])
                   for m in self.wire("drive_capture_config")]
        self.assertEqual(configs, [(640, 55, 0.0, 15), (1280, 75, 0.00002, 12)])
        self.assertEqual((motor.RT_PROFILE["min_change"], motor.PRECISION_PROFILE["min_change"]),
                         (0.0, 0.00002))
        self.assertEqual(self.wire("drive_capture_config")[0]["session_id"], self.session.id)

    async def test_profile_is_restored_when_the_run_fails(self):
        self.planner("this is not a command")
        with self.assertRaises(motor.SafeFailure), patch.object(motor, "_MAX_BAD_TICKS", 1), \
                self.assertLogs("partyline.desktop_drive_motor", "WARNING"):
            await self.run_motor()
        self.assertFalse(self.session.realtime_active)
        self.assertEqual(self.wire("drive_capture_config")[-1]["max_long_edge"], 1280)

    async def test_live_steering_reaches_the_next_tick_prompt_once(self):
        planner = self.planner("key_burst {\"keys\": [\"a\"]}", "key_burst {\"keys\": [\"b\"]}", 'done "ok"',
                               hook=lambda n: self.session.steer("  go left now ") if n == 1 else None)
        await self.run_motor()
        self.assertEqual([c["prompt"]["steer"] for c in planner.calls], [[], ["go left now"], []])
        self.assertEqual(self.session.view()["messages"][0]["text"], "go left now")
        self.assertEqual(self.session.drain_steering(), [])
        self.session.steer("   ")
        self.assertEqual(self.session.drain_steering(), [])

    async def test_hud_is_throttled_and_say_is_shown(self):
        self.planner(*['key_burst {"key": "a", "ms": 50}'] * 4, 'say "Boss ahead"', 'done "Over"')
        await self.run_motor()
        huds = [(m["status"], m["text"]) for m in self.wire("drive_hud")]
        self.assertEqual(huds, [("driving", "play the game"), ("driving", "Boss ahead"), ("idle", "Over")])

    async def test_max_ticks_and_static_frame_yield_is_bounded(self):
        planner = self.planner('key_burst {"key": "a", "ms": 50}')
        timeouts, real_wait_for = [], asyncio.wait_for

        async def fake_wait_for(coro, timeout):
            if timeout != 0.025:
                return await real_wait_for(coro, timeout)
            timeouts.append(timeout)
            coro.close()
            raise TimeoutError

        with patch("partyline.desktop_drive_motor.asyncio.wait_for", fake_wait_for):
            self.assertEqual(await self.run_motor(max_ticks=3), (motor.RESUME_PLANNER, False))
        self.assertEqual(len(planner.calls), 3)
        self.assertEqual(timeouts, [0.025, 0.025])  # first frame is fresh; the two repeats yield briefly

    async def test_terminal_commands_close_the_stream_without_draining_the_tail(self):
        for reply, expected in (('done "Won"\n', ("Won", False)), ('ask "Retry?"\n', ("Retry?", True)),
                                ('realtime_mode {"enabled": false}\n', (motor.RESUME_PLANNER, False))):
            self.planner(reply, block_tail=True)
            self.assertEqual(await asyncio.wait_for(self.run_motor(), 2), expected)
            self.session.awaiting_input = False

    async def test_redundant_enable_is_idempotent_and_never_dispatched(self):
        planner = self.planner('realtime_mode {"enabled": true}\n', 'done "Finished"\n')
        self.assertEqual(await self.run_motor(), ("Finished", False))
        self.assertEqual(len(planner.calls), 2)
        self.assertEqual(self.wire("drive_cmd"), [])

    async def test_actions_before_a_malformed_item_are_kept(self):
        planner = self.planner('key_burst {"key": "a", "ms": 50}\nnot a command at all', 'done "ok"')
        result = Result()
        summary = await motor.run_realtime_motor(
            Mock(), self.session, self.settings, "play", result)
        self.assertEqual(summary, ("ok", False))
        self.assertEqual(planner.calls[1]["prompt"]["last"], [["key_burst", {"key": "a", "ms": 50}]])
        self.assertEqual([a["verb"] for a in result.actions], ["key_burst"])

    async def test_a_handoff_outdates_the_planners_reading_even_when_the_action_count_is_unchanged(self):
        self.planner('click 3 4\ndone "Finished"\n')
        result = Result(ok=True, actions=[{"verb": "move", "args": {"x": 1, "y": 1}}] * 200)
        self.session.changed.clear()
        result._landing = self.session.latest[0].seq, 200, {"window": {"title": "Before"}, "elements": []}
        self.assertIsNotNone(landed_context(self.session, result))
        await motor.run_realtime_motor(Mock(), self.session, self.settings, "play", result)
        self.assertEqual((len(result.actions), result.actions[-1]["verb"]), (200, "click"))
        self.assertIsNone(landed_context(self.session, result))

    async def test_ask_pauses_for_the_user(self):
        self.planner('ask "Which level?"')
        summary, needs_input = await self.run_motor()
        self.assertEqual((summary, needs_input), ("Which level?", True))
        self.assertTrue(self.session.awaiting_input)
        self.assertEqual(self.session.view()["messages"][-1]["kind"], "question")

    async def test_large_frames_are_downscaled_and_pointer_coordinates_mapped_back(self):
        buf = io.BytesIO()
        Image.new("RGB", (1280, 720), "navy").save(buf, "JPEG", quality=90)
        meta = decode_binary(packet(
            1, buf.getvalue(), session_id=self.session.id, seq=9, width=1280, height=720,
            monitor_left=0, monitor_top=0, monitor_width=1280, monitor_height=720, ts=1.0))[0]
        self.session.latest = None
        self.session.frame(meta, buf.getvalue())
        planner = self.planner('click 320 180\ndone "Clicked"')
        await self.run_motor()
        sent_jpeg = planner.calls[0]["jpeg"]
        self.assertLess(len(sent_jpeg), len(buf.getvalue()))
        self.assertEqual(Image.open(io.BytesIO(sent_jpeg)).size, (640, 360))
        self.assertEqual((planner.calls[0]["prompt"]["w"], planner.calls[0]["prompt"]["h"]), (640, 360))
        click = next(m for m in self.wire("drive_cmd") if m["verb"] == "click")
        self.assertEqual((click["args"]["x"], click["args"]["y"]), (640, 360))

    async def test_game_tick_updates_held_and_failed_ack_keeps_keys_for_release(self):
        await self.session.command("game_tick", {"keys": ["w"], "dx": 3})
        self.assertEqual(self.session.held, {"w"})
        await self.session.command("set_keys", {"keys": ["a", "d"]})
        self.assertEqual(self.session.held, {"a", "d"})
        await self.session.command("move_relative", {"dx": 5, "dy": 1})
        verbs = [m["verb"] for m in self.wire("drive_cmd")]
        self.assertEqual(verbs, ["game_tick", "set_keys", "move_relative"])
        self.ack = False
        with self.assertRaises(ValueError):
            await self.session.command("set_keys", {"keys": ["q"]})
        self.assertEqual(self.session.held, {"a", "d", "q"})  # fail closed: release_keys still frees them


class RealtimeFallbackTests(MotorTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.session.device["capabilities"] = ()

    async def test_helper_without_realtime_input_gets_plain_hold_release_wait(self):
        await self.session.command("set_keys", {"keys": ["w"]})
        await self.session.command("set_keys", {"keys": ["a"]})
        await self.session.command("key_burst", {"keys": ["space", "x"], "ms": 40})
        await self.session.command("move_relative", {"dx": 4, "dy": 4})
        await self.session.command("game_tick", {"dx": 4})
        cmds = [(m["verb"], m["args"]) for m in self.wire("drive_cmd")]
        self.assertEqual(cmds, [
            ("hold", {"key": "w"}), ("release", {"key": "w"}), ("hold", {"key": "a"}),
            ("hold", {"key": "space"}), ("hold", {"key": "x"}), ("wait", {"ms": 40}),
            ("release", {"key": "space"}), ("release", {"key": "x"}),
        ])
        self.assertEqual(self.session.held, {"a"})

    async def test_capture_profile_is_a_noop_and_motor_still_runs(self):
        planner = self.planner('set_keys {"keys": ["w"]}', 'done "Done"')
        self.assertEqual(await self.run_motor(), ("Done", False))
        self.assertEqual(self.wire("drive_capture_config"), [])
        self.assertEqual(len(planner.calls), 2)
        self.assertEqual([m["verb"] for m in self.wire("drive_cmd")], ["hold", "release"])


class MotorHandoffTests(MotorTestCase):
    async def test_planner_hands_off_to_motor_and_resumes_when_realtime_ends(self):
        planner = self.planner(
            'realtime_mode {"enabled": true}', 'set_keys {"keys": ["w"]}',
            'realtime_mode {"enabled": false}', 'done "Handled the menu"')
        self.session.task = None
        result = await self.session.run(text="play the game then pick the next one")
        self.assertEqual((result.status, result.summary), ("done", "Handled the menu"))
        self.assertEqual([c.get("fast", False) for c in planner.calls], [False, True, True, False])
        self.assertEqual(self.session.held, set())
        self.assertFalse(self.session.realtime_active)

    async def test_handoff_does_not_wait_for_the_planner_stream_tail(self):
        self.planner('realtime_mode {"enabled": true}\n', 'done "Played"\n', block_tail=True)
        self.session.task = None
        result = await asyncio.wait_for(self.session.run(text="play"), 3)
        self.assertEqual((result.status, result.summary), ("done", "Played"))

    async def test_motor_done_and_ask_end_the_directive(self):
        self.planner('realtime_mode {"enabled": true}', 'done "Finished playing"')
        self.session.task = None
        result = await self.session.run(text="play")
        outcome = (result.status, result.summary, result.needs_input)
        self.assertEqual(outcome, ("done", "Finished playing", False))
        self.planner('realtime_mode {"enabled": true}', 'ask "Retry?"')
        result = await self.session.run(text="play again")
        outcome = (result.status, result.summary, result.needs_input)
        self.assertEqual(outcome, ("needs_input", "Retry?", True))


def _call(name, **args):
    return {"type": "function_call", "id": name, "name": name, "arguments": json.dumps(args)}


def _turn(*calls):
    return [event("response.output_item.done", item=c) for c in calls] + [
        event("response.completed", response={"id": "r", "output": list(calls)})]


@patch.dict("os.environ", {"OPENAI_API_KEY": "sk-test"})
class ResponsesSocketMotorTests(MotorTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.settings = SimpleNamespace(planner_model="openai:gpt-6.1-terra")

    def connect(self, *sockets, error=None):
        mock = AsyncMock(side_effect=error) if error else AsyncMock(side_effect=list(sockets))
        patcher = patch("partyline.desktop_drive_openai_ws.websockets.connect", mock)
        patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    async def test_one_persistent_socket_streams_every_tick_and_closes_on_exit(self):
        fake = FakeSocket(_turn(_call("set_keys", keys=["w"])) + _turn(_call("key_burst", key="b", ms=20))
                          + _turn(_call("done", text="Level cleared")))
        connect = self.connect(fake)
        https = patch.object(motor._tools, "open_plan_stream", Mock(side_effect=AssertionError))
        with https:
            self.assertEqual(await self.run_motor(), ("Level cleared", False))
        connect.assert_awaited_once()
        self.assertEqual(connect.await_args.args[0], "wss://api.openai.com/v1/responses")
        self.assertEqual([b["type"] for b in fake.sent], ["response.create"] * 3)
        body = fake.sent[1]
        self.assertEqual((body["reasoning"], body["max_output_tokens"], body["instructions"]),
                         ({"effort": "none"}, 256, motor.REALTIME_GRAMMAR))
        self.assertEqual({t["name"] for t in body["tools"]},
                         {t["name"] for t in motor._tools.realtime_tools_for_vendor("openai")})
        self.assertEqual(json.loads(body["input"][0]["content"][0]["text"])["held"], ["w"])
        self.assertEqual([m["verb"] for m in self.wire("drive_cmd")][:2], ["set_keys", "key_burst"])
        self.assertGreaterEqual(fake.close_count, 1)
        self.assertEqual(self.session.held, set())

    async def test_socket_is_closed_when_the_run_raises(self):
        item = event("response.output_item.done", item=_call("set_keys", keys=["w"]))
        fake = FakeSocket([item, RuntimeError("boom")])  # fails after an item: no HTTPS fallback
        self.connect(fake)
        with self.assertRaises(RuntimeError):
            await self.run_motor()
        self.assertEqual(self.session.held, set())
        self.assertGreaterEqual(fake.close_count, 1)

    async def test_socket_failure_falls_back_to_https_for_the_rest_of_the_run(self):
        connect = self.connect(error=OSError("refused"))
        usage = []
        planner = self.planner('set_keys {"keys": ["w"]}', 'done "Fell back"')
        self.assertEqual(await self.run_motor(on_usage=usage.append), ("Fell back", False))
        connect.assert_awaited_once()  # a failed socket is not retried on later ticks of the same run
        self.assertEqual(len(planner.calls), 2)
        self.assertEqual(planner.calls[0]["system_prompt"], motor.REALTIME_GRAMMAR)
        self.assertEqual(self.wire("drive_cmd")[0]["verb"], "set_keys")

    async def test_patched_https_planner_and_other_vendors_never_open_a_socket(self):
        connect = self.connect(error=AssertionError)
        planner = self.planner('done "https"')
        with patch.object(motor, "stream_plan", Mock()):
            self.assertEqual(await self.run_motor(), ("https", False))
        self.settings = SimpleNamespace(planner_model="gemini:gemini-live-1")
        self.planner('done "gemini"')
        self.assertEqual(await self.run_motor(), ("gemini", False))
        connect.assert_not_awaited()
        self.assertEqual(len(planner.calls), 1)


class RepeatGuardTests(unittest.TestCase):
    def test_near_pointer_repeats_and_two_breakers(self):
        click = lambda x, y, b="left": ("click", {"x": x, "y": y, "button": b})  # noqa: E731
        self.assertTrue(motor.near_same(click(10, 10), click(34, 34)))
        self.assertFalse(motor.near_same(click(10, 10), click(35, 10)))
        self.assertFalse(motor.near_same(click(10, 10), click(10, 10, "right")))
        self.assertFalse(motor.near_same(click(1, 1), ("double", {"x": 1, "y": 1})))
        self.assertFalse(motor.near_same(("scroll", {"x": 1, "y": 1, "dx": 0, "dy": 1}),
                                         ("scroll", {"x": 1, "y": 1, "dx": 0, "dy": 5})))
        stagnant = motor.RepeatGuard()
        self.assertEqual([stagnant.update([click(5, 5)], False) for _ in range(3)], [None, None, "stagnant"])
        moving = motor.RepeatGuard()
        trips = [moving.update([click(5 + i, 5)], True) for i in range(5)]
        self.assertEqual(trips, [None] * 4 + ["repeat"])
        capped = motor.RepeatGuard()
        flags = [None, True, True, False, False]
        self.assertEqual([capped.update([click(5, 5)], f) for f in flags],
                         [None, None, None, None, "repeat"])
        moving.reset()
        self.assertIsNone(moving.update([click(5, 5)], True))

    def test_click_element_near_same_and_oscillation_detection(self):
        el = lambda name, **kw: ("click_element", {"name": name, **kw})  # noqa: E731
        self.assertTrue(motor.near_same(el("Settings", role="Button"), el("  settings  ", index=0)))
        self.assertTrue(motor.near_same(el("Save", button="left"), el("save")))
        self.assertFalse(motor.near_same(el("Save", button="right"), el("Save", button="left")))
        self.assertFalse(motor.near_same(el("Save"), el("Cancel")))
        self.assertFalse(motor.near_same(el(""), el("  ")))

        cycle2 = motor.RepeatGuard()
        seq2 = [el("Heading A"), el("Accordion B"), el("heading a ", index=1), el("accordion b")]
        self.assertEqual([cycle2.update([a], True) for a in seq2], [None, None, None, "oscillation"])

        cycle3 = motor.RepeatGuard()
        seq3 = [el("A"), el("B"), el("C"), el("a"), el("b"), el("c")]
        self.assertEqual([cycle3.update([a], True) for a in seq3], [None] * 5 + ["oscillation"])

        no_osc = motor.RepeatGuard(detect_oscillation=False)
        self.assertEqual([no_osc.update([a], True) for a in seq2], [None] * 4)
        self.assertEqual([no_osc.update([el("X")], False) for _ in range(3)], [None, None, "stagnant"])
        # Consecutive repeats never misclassify as oscillation.
        consec = motor.RepeatGuard()
        self.assertEqual([consec.update([el("X")], True) for _ in range(5)], [None] * 4 + ["repeat"])

    def test_click_element_cross_matches_pixel_click_in_cycles(self):
        click = lambda x, y, b="left": ("click", {"x": x, "y": y, "button": b})  # noqa: E731
        el = lambda name, **kw: ("click_element", {"name": name, **kw})  # noqa: E731
        self.assertTrue(motor.near_same(el("Save", _x=100, _y=200), click(110, 210)))
        self.assertTrue(motor.near_same(el("Save", button=None, _x=100, _y=200), click(110, 210)))
        self.assertTrue(motor.near_same(click(110, 210), el("Save", x=100, y=200)))
        self.assertFalse(motor.near_same(el("Save", _x=100, _y=200), click(130, 200)))
        self.assertFalse(motor.near_same(el("Save", _x=100, _y=200, button="right"), click(100, 200)))
        self.assertFalse(motor.near_same(el("Save"), click(100, 200)))

        # Switching one turn from click_element to pixel click still trips 2-step oscillation.
        guard = motor.RepeatGuard()
        seq = [
            [el("Heading A", _x=10, _y=10)],
            [el("Accordion B", _x=80, _y=40)],
            [click(14, 12)],
            [el("Accordion B", _x=80, _y=40)],
        ]
        self.assertEqual([guard.update(batch, True) for batch in seq], [None, None, None, "oscillation"])

    def test_scroll_streak_and_bounded_nudge(self):
        from partyline.desktop_drive_guard import SCROLL_NUDGE, bounded_loop_step

        scroll = lambda dy=-5: ("scroll", {"x": 100, "y": 200, "dx": 0, "dy": dy})  # noqa: E731
        guard = motor.RepeatGuard()
        self.assertIsNone(guard.update([scroll(-3)], True))
        self.assertIsNone(guard.update([scroll(-4)], True))
        self.assertEqual(guard.scroll_streak, 2)
        self.assertIsNone(guard.update([("click", {"x": 1, "y": 1, "button": "left"})], True))
        self.assertEqual(guard.scroll_streak, 0)

        for idx in range(1, 4):
            trip = guard.update([scroll(-idx)], True)
            _, nudge, stop = bounded_loop_step(guard, trip, False)
        self.assertEqual(guard.scroll_streak, 3)
        self.assertIsNone(stop)
        self.assertEqual(nudge, SCROLL_NUDGE)

        # Harder repeat stop still wins at MAX_BOUNDED_REPEAT.
        guard.reset()
        for _ in range(4):
            trip = guard.update([scroll(-5)], True)
            _, nudge, stop = bounded_loop_step(guard, trip, False)
        self.assertIsNone(nudge)
        self.assertIsNotNone(stop)

        # A failed turn with no executed actions resets scroll_streak.
        from partyline.desktop_drive_guard import handle_problem

        guard.reset()
        guard.update([scroll(-3)], True)
        guard.update([scroll(-4)], True)
        self.assertEqual(guard.scroll_streak, 2)
        handle_problem(True, guard, [], True, 0, "no match", False, lambda f, p, _ok: (f + 1, p))
        self.assertEqual(guard.scroll_streak, 0)


class MotorFeedbackTests(unittest.TestCase):
    def test_feedback_tracks_stagnation_and_visual_change(self):
        from partyline.desktop_drive_motor_state import MotorTracker, frame_change_pct

        def jpeg(color):
            out = io.BytesIO()
            Image.new("RGB", (32, 32), color).save(out, format="JPEG")
            return out.getvalue()

        black, white = jpeg("black"), jpeg("white")
        tracker = MotorTracker()
        self.assertIsNone(frame_change_pct(None, black))
        self.assertIsNone(tracker.observe(black, 1, [])['changed'])
        action = [["set_keys", {"keys": ["up"]}]]
        self.assertEqual(tracker.observe(black, 1, action)['stagnant'], 1)
        feedback = tracker.observe(black, 2, action)
        self.assertEqual(feedback['stagnant'], 2)
        self.assertFalse(feedback['history'][-1]['changed'])
        self.assertTrue(tracker.observe(white, 3, action)['changed'])
        self.assertEqual(tracker.stagnant, 0)
        for seq in range(4, 9):
            feedback = tracker.observe(white, seq, [])
        self.assertEqual(len(feedback["history"]), 5)
        self.assertTrue(all(not tick["a"] for tick in feedback["history"]))

    def test_motor_settings_proxy_preserves_other_fields(self):
        from partyline.desktop_drive_motor_state import resolve_motor_settings

        settings = SimpleNamespace(planner_model="fake:planner", motor_model="fake:motor",
                                   motor_base_url="https://example.test", other=42)
        proxy = resolve_motor_settings(settings)
        self.assertEqual((proxy.planner_model, proxy.planner_base_url, proxy.other),
                         ("fake:motor", "https://example.test", 42))
        self.assertEqual(settings.planner_model, "fake:planner")
