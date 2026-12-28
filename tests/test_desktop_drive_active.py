import inspect
import io
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
from PIL import Image
from pydantic import ValidationError

from partyline.desktop_drive_commands import GRAMMAR, MAX_ACTIONS, MAX_TURNS
from partyline.desktop_drive_events import Owner
from partyline.desktop_drive_protocol import Ack, Frame, decode_binary
from partyline.desktop_drive_routes import Drive
from partyline.desktop_drive_session import DriveSession
from partyline.desktop_drive_tools import ToolCall
from tests.test_desktop_drive_engine import frame


class ActiveLoopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        env_patch = patch.dict(os.environ, {}, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.hub = Mock()
        self.hub.runtime.db.get_setting.return_value = None
        self.sent = []

        async def send_json(msg):
            self.sent.append(msg)
            if msg["type"] == "drive_cmd":
                self.session.ack(Ack(**msg, ok=True))

        device = {"socket": SimpleNamespace(send_json=send_json), "owner_id": 1}
        self.session = DriveSession(self.hub, device, Owner(owner_label="Me", device_id="d",
                                                            user_id=1), None)
        self.session.frame(*decode_binary(frame(self.session.id)))

    async def test_timeouts_and_active_prompt_rules(self):
        self.assertEqual(MAX_TURNS, 40)
        self.assertEqual(inspect.signature(DriveSession.submit).parameters["timeout"].default, 240)
        self.assertEqual(Drive(instruction="open menu").timeout_s, 240)
        self.assertEqual(Drive(instruction="open menu", timeout_s=600).timeout_s, 600)
        with self.assertRaises(ValidationError):
            Drive(instruction="open menu", timeout_s=601)
        self.assertIn("ACT, DO NOT JUST NARRATE", GRAMMAR)
        self.assertIn("zoom(", GRAMMAR)
        self.assertIn("note(", GRAMMAR)

    async def test_structured_tools_zoom_roi_and_corrupt_frame_handling(self):
        buf = io.BytesIO()
        Image.new("RGB", (640, 480), (20, 40, 60)).save(buf, format="JPEG", quality=90)
        self.session.latest = None
        self.session.frame(
            Frame(session_id=self.session.id, seq=10, width=640, height=480,
                  monitor_left=0, monitor_top=0, monitor_width=640, monitor_height=480, ts=2.0),
            buf.getvalue(),
        )
        calls = []

        async def zoom_then_click(client, settings, prompt, jpeg, *, zoom_jpeg=None,
                                  zoom_region=None, on_usage=None):
            calls.append((json.loads(prompt), zoom_jpeg, zoom_region))
            if len(calls) == 1:
                yield "Let me inspect the small label first.\n"
                yield ToolCall("zoom", {"x": 320, "y": 240, "width": 200, "height": 160})
            elif len(calls) == 2:
                yield ToolCall("click", {"x": 335, "y": 250})
            else:
                yield ToolCall("done", {"text": "Clicked target after zooming."})

        with patch("partyline.desktop_drive_loop.stream_plan", zoom_then_click):
            res = await self.session.run(text="click the tiny checkbox")
        self.assertTrue(res.ok)
        self.assertEqual(res.summary, "Clicked target after zooming.")
        self.assertEqual(res.actions, [{"verb": "click", "args": {"x": 335, "y": 250, "button": "left"}}])
        self.assertEqual(len(calls), 3)
        self.assertIsNone(calls[0][1])
        self.assertEqual(calls[1][2], {"x": 220, "y": 160, "width": 200, "height": 160,
                                       "image_width": 640, "image_height": 480})
        self.assertEqual(calls[1][0]["zoom_region"], calls[1][2])
        with Image.open(io.BytesIO(calls[1][1])) as cropped:
            self.assertEqual(cropped.size, (200, 160))
        self.assertIsNone(calls[2][1])
        self.assertNotIn("zoom_region", calls[2][0])
        self.assertTrue(any(m.get("type") == "drive_hud" and m.get("text") == "Zooming" for m in self.sent))

        self.session.frame(
            Frame(session_id=self.session.id, seq=11, width=640, height=480,
                  monitor_left=0, monitor_top=0, monitor_width=640, monitor_height=480, ts=3.0),
            b"corrupt-jpeg",
        )

        async def bad_zoom(*args, **kwargs):
            yield ToolCall("zoom", {"x": 100, "y": 100})

        with patch("partyline.desktop_drive_loop.stream_plan", bad_zoom):
            bad = await self.session.run(text="inspect the small icon")
        self.assertFalse(bad.ok)
        self.assertEqual(bad.summary, "Could not zoom into the current screen frame.")

    async def test_notes_scratchpad_bounded_and_never_clobbers_overlay(self):
        await self.session.set_overlay(text="User overlay", color="amber")
        self.sent.clear()
        seen_prompts = []

        async def take_notes(client, settings, prompt, jpeg, **kwargs):
            seen_prompts.append(json.loads(prompt))
            if len(seen_prompts) == 1:
                for idx in range(15):
                    yield ToolCall("note", {"text": f"item-{idx}"})
            else:
                yield ToolCall("click", {"x": 10, "y": 20})
                yield ToolCall("done", {"text": "Applied noted items"})

        with patch("partyline.desktop_drive_loop.stream_plan", take_notes):
            res = await self.session.run(text="read notes and fill form")
        self.assertTrue(res.ok)
        self.assertEqual(len(seen_prompts), 2)
        self.assertNotIn("notes", seen_prompts[0])
        self.assertEqual(seen_prompts[1]["notes"], [f"item-{idx}" for idx in range(3, 15)])
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual([m["text"] for m in overlays], ["Applied noted items"])

        # Endless note-only turns stop at the 3-turn consecutive cap.
        note_turns = 0

        async def endless_notes(*args, **kwargs):
            nonlocal note_turns
            note_turns += 1
            yield ToolCall("note", {"text": f"loop-{note_turns}"})

        with patch("partyline.desktop_drive_loop.stream_plan", endless_notes):
            capped = await self.session.run(text="keep noting")
        self.assertFalse(capped.ok)
        self.assertEqual(note_turns, 3)

    async def test_continuation_nudge_mixed_cap_and_overlay_say_precedence(self):
        prompts = []

        async def narrate_then_act(client, settings, prompt, jpeg, **kwargs):
            prompts.append(json.loads(prompt))
            if len(prompts) == 1:
                yield ToolCall("say", {"text": "I'll bring the document forward now."})
            else:
                yield ToolCall("click", {"x": 30, "y": 20})
                yield ToolCall("done", {"text": "Brought the document forward."})

        with patch("partyline.desktop_drive_loop.stream_plan", narrate_then_act):
            res = await self.session.run(text="read the document and update settings")
        self.assertTrue(res.ok)
        self.assertEqual(len(prompts), 2)
        self.assertIn("Execute the desktop actions now", prompts[1]["continuation_nudge"])
        self.assertEqual(res.actions, [{"verb": "click", "args": {"x": 30, "y": 20, "button": "left"}}])

        # say-only followed by nudged say-only or nudged note-only stops at 2 turns.
        for second_tool in (ToolCall("say", {"text": "Still disabled."}),
                            ToolCall("note", {"text": "noted detail"})):
            turns = []

            async def seq(client, settings, prompt, jpeg, second=second_tool, seen=turns, **kwargs):
                seen.append(json.loads(prompt))
                if len(seen) == 1:
                    yield ToolCall("say", {"text": "Checking the panel."})
                else:
                    yield second

            with patch("partyline.desktop_drive_loop.stream_plan", seq):
                out = await self.session.run(text="check panel status")
            self.assertTrue(out.ok)
            self.assertEqual(len(turns), 2)
            self.assertEqual(out.actions, [])

        # Mixed note -> note -> say must NOT nudge into a 4th zero-action turn.
        mixed_turns = 0

        async def note_note_say(*args, **kwargs):
            nonlocal mixed_turns
            mixed_turns += 1
            if mixed_turns <= 2:
                yield ToolCall("note", {"text": f"n-{mixed_turns}"})
            else:
                yield ToolCall("say", {"text": "Only spoke on turn 3."})

        with patch("partyline.desktop_drive_loop.stream_plan", note_note_say):
            mixed = await self.session.run(text="check multi-step notes")
        self.assertTrue(mixed.ok)
        self.assertEqual(mixed_turns, 3)
        self.assertEqual(mixed.summary, "Only spoke on turn 3.")

        # overlay -> say and clear -> say must NOT receive a continuation nudge.
        for first_tool in (ToolCall("overlay", {"text": "Banner", "color": "amber"}),
                           ToolCall("clear_overlay", {})):
            ov_turns = 0

            async def ov_then_say(*args, first=first_tool, **kwargs):
                nonlocal ov_turns
                ov_turns += 1
                yield first
                yield ToolCall("say", {"text": "Updated display."})

            with patch("partyline.desktop_drive_loop.stream_plan", ov_then_say):
                out = await self.session.run(text="update display")
            self.assertTrue(out.ok)
            self.assertEqual(ov_turns, 1)
            self.assertEqual(out.summary, "Updated display.")

    async def test_turn_diagnostic_log_is_safe_and_say_nudge_deduplicates_chat(self):
        async def secret_turn(*args, **kwargs):
            yield ToolCall("say", {"text": "SECRET_OVERLAY_TEXT"})
            yield ToolCall("click", {"x": 42, "y": 17})
            yield ToolCall("done", {"text": "SECRET_DONE_TEXT"})

        with patch("partyline.desktop_drive_loop.stream_plan", secret_turn), \
                self.assertLogs("partyline.desktop_drive_loop", level="INFO") as logs:
            res = await self.session.run(text="SECRET_USER_SPEECH")
        self.assertTrue(res.ok)
        turn_logs = [line for line in logs.output if "desktop drive turn=" in line]
        self.assertEqual(len(turn_logs), 1)
        self.assertIn("desktop drive turn=0 tools=['say', 'click', 'done'] actions=1", turn_logs[0])
        for forbidden in ("SECRET_OVERLAY_TEXT", "SECRET_DONE_TEXT", "SECRET_USER_SPEECH", "42", "17"):
            self.assertNotIn(forbidden, turn_logs[0])

        # A say-nudged turn repeating the same text via say, done, or plain text records no duplicate.
        for second in (
            ToolCall("say", {"text": "Already checked. "}),
            ToolCall("done", {"text": "Already checked. "}),
            "Already checked.\n",
        ):
            self.session.chat.clear()
            calls = 0

            async def repeated(*args, second_item=second, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 1:
                    yield ToolCall("say", {"text": "Already checked."})
                else:
                    yield second_item

            with patch("partyline.desktop_drive_loop.stream_plan", repeated):
                out = await self.session.run(text="check once")
            self.assertTrue(out.ok)
            assistant_msgs = [m["text"] for m in self.session.view()["messages"] if m["role"] == "assistant"]
            self.assertEqual(assistant_msgs, ["Already checked."])

    async def test_invalid_tool_call_fails_closed_and_record_usage_hook_fires(self):
        async def bad_tool(*args, **kwargs):
            yield ToolCall("click", {"x": "oops", "y": 10})

        with patch("partyline.desktop_drive_loop.stream_plan", bad_tool):
            bad = await self.session.run(text="click bad")
        self.assertFalse(bad.ok)
        self.assertEqual(bad.summary, "Planner reply could not be understood as desktop commands.")

        recorded = []
        self.session.record_usage = lambda **kw: recorded.append(kw)
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna",
            "decision_model": "local",
        })
        sse = (
            'event: response.output_item.done\n'
            'data: {"type":"response.output_item.done","item":{"id":"fc_1","type":"function_call",'
            '"name":"done","arguments":"{\\"text\\":\\"Checked\\"}"}}\n\n'
            'event: response.completed\n'
            'data: {"type":"response.completed","response":{"usage":{"input_tokens":400,'
            '"input_tokens_details":{"cached_tokens":100},"output_tokens":20}}}\n\n'
        )
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
            client = httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=sse))
            )
            with patch("partyline.desktop_drive_loop.httpx.AsyncClient", return_value=client):
                ok = await self.session.run(text="check status")
        self.assertTrue(ok.ok)
        self.assertEqual(ok.summary, "Checked")
        self.assertEqual(recorded, [{
            "role": "planner", "vendor": "openai", "model": "gpt-6-luna",
            "input_tokens": 400, "cached_tokens": 100, "output_tokens": 20, "provider_cost_usd": None,
        }])

        # A turn one action over the cap still records usage on turn 1 AND turn 2;
        # native ask followed by a text move line never moves the pointer.
        recorded.clear()
        turn = 0
        over_cap_sse = "".join(
            f'event: response.output_item.done\ndata: {{"type":"response.output_item.done","item":'
            f'{{"id":"m{i}","type":"function_call","name":"move","arguments":"{{\\"x\\":{i},\\"y\\":1}}"}}}}\n\n'
            for i in range(MAX_ACTIONS + 1)
        ) + (
            'event: response.completed\ndata: '
            + json.dumps({"type": "response.completed",
                          "response": {"usage": {"input_tokens": 111, "output_tokens": 22}}}) + '\n\n'
        )
        ask_with_prefix_and_suffix_sse = (
            'event: response.output_text.delta\n'
            'data: {"type":"response.output_text.delta","delta":"move 12 34\\n"}\n\n'
            'event: response.output_item.done\n'
            'data: {"type":"response.output_item.done","item":{"id":"a1","type":"function_call",'
            '"name":"ask","arguments":"{\\"text\\":\\"Continue?\\"}"}}\n\n'
            'event: response.output_text.delta\n'
            'data: {"type":"response.output_text.delta","delta":"move 50 50\\n"}\n\n'
            'event: response.completed\ndata: '
            + json.dumps({"type": "response.completed",
                          "response": {"usage": {"input_tokens": 222, "output_tokens": 11}}}) + '\n\n'
        )

        def multi(_req):
            nonlocal turn
            turn += 1
            return httpx.Response(200, text=over_cap_sse if turn == 1 else ask_with_prefix_and_suffix_sse)

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
            client = httpx.AsyncClient(transport=httpx.MockTransport(multi))
            with patch("partyline.desktop_drive_loop.httpx.AsyncClient", return_value=client):
                res = await self.session.run(text="move then ask")
        self.assertTrue(res.ok and res.needs_input)
        self.assertEqual(len(res.actions), MAX_ACTIONS)
        self.assertEqual([r["input_tokens"] for r in recorded], [111, 222])
