import asyncio
import io
import json
import os
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import Mock, patch

from partyline.desktop_drive_commands import (
    GRAMMAR, OVERLAY_COLORS, STAGNANT_NUDGE, build_turn_prompt, parse_command)
from partyline.desktop_drive_events import Owner
from partyline.desktop_drive_instant import instant
from partyline.desktop_drive_protocol import Ack, CaptureConfig, Frame, Start, decode_binary
from partyline.desktop_drive_session import DriveSession
from partyline.desktop_drive_stt import as_wav


def packet(kind, data, **meta):
    encoded = json.dumps(meta).encode()
    return bytes([kind]) + len(encoded).to_bytes(4, "big") + encoded + data


def frame(session_id, seq=1):
    return packet(1, b"jpeg", session_id=session_id, seq=seq, width=100, height=50,
                  monitor_left=-200, monitor_top=0, monitor_width=200, monitor_height=100, ts=1.5)


class ProtocolTests(unittest.TestCase):
    def test_binary(self):
        meta, jpeg = decode_binary(frame("one"))
        self.assertIsInstance(meta, Frame)
        self.assertEqual((meta.monitor_left, jpeg), (-200, b"jpeg"))
        meta, data = decode_binary(packet(2, b"1234", session_id="one", sample_rate=16000,
                                          channels=1, format="pcm16", final=True))
        with wave.open(io.BytesIO(as_wav(data, meta))) as wav:
            self.assertEqual((wav.getnchannels(), wav.getframerate(), wav.readframes(2)), (1, 16000, data))
        for bad in (b"", bytes(7), b"\1\0\0\0\x08{}", packet(1, b"x"), frame("one")[:-4]):
            with self.assertRaises(ValueError):
                decode_binary(bad)
        start = Start(session_id="one")
        config = CaptureConfig(session_id="one")
        self.assertEqual((start.min_change, start.max_fps), (0.00002, 12))
        self.assertEqual((config.min_change, config.max_fps), (0.00002, 12))

    def test_instant(self):
        for phrase, key in (("previous tab", "ctrl+shift+tab"), ("Next tab.", "ctrl+tab"),
                            ("page up", "pageup"), ("scroll down page", "pagedown"), ("reload", "ctrl+r"),
                            ("go back", "alt+left"), ("go forward", "alt+right"), ("undo", "ctrl+z"),
                            ("press CTRL+V", "ctrl+v"), ("zoom in", "ctrl+="), ("zoom out", "ctrl+-"),
                            ("refresh", "ctrl+r"), ("find", "ctrl+f"),
                            ("left", "left"), ("right", "right"), ("up", "up"), ("down", "down"),
                            ("enter", "enter"), ("escape", "escape"), ("backspace", "backspace"),
                            ("close window", "alt+f4")):
            self.assertEqual(instant(phrase), ("press", {"key": key}))
        self.assertEqual(instant("double click"), ("double", {}))
        self.assertEqual(instant("click"), ("click", {"button": "left"}))
        self.assertEqual(instant("right click"), ("click", {"button": "right"}))
        self.assertEqual(instant('type "Hi  there"'), ("type", {"text": "Hi  there"}))
        self.assertEqual(instant('type "how are you?"'), ("type", {"text": "how are you?"}))
        self.assertEqual(instant("scroll down 4"), ("scroll", {"dx": 0, "dy": -4}))
        self.assertEqual(instant("scroll up")[1]["dy"], 3)
        for phrase in ("click then reload", "press a and b", 'type "a" then click', "click the title",
                       "scroll up 999", "type unquoted", "find it", "why didn't scroll down work?",
                       "scroll down?", "undo?", "reload?", "click?", "press enter?",
                       "left side", "go up there", "close window please", "left?", "enter?"):
            self.assertIsNone(instant(phrase))

    def test_grammar(self):
        for line, args in (
            ("move -2 100", {"x": 0, "y": 49}), ("double 1 2", {"x": 1, "y": 2}),
            ("drag 1 2 3 -4", {"x1": 1, "y1": 2, "x2": 3, "y2": 0}),
            ("click 100 50 middle", {"x": 99, "y": 49, "button": "middle"}),
            ("scroll 5 6 -2 4", {"x": 5, "y": 6, "dx": -2, "dy": 4}),
            ("hold ctrl", {"key": "ctrl"}), ("release ctrl", {"key": "ctrl"}), ("wait 40", {"ms": 40}),
            ('ask "Which option?"', {"text": "Which option?"}),
            ("clear", {}),
            ('overlay {"text": "Hello"}', {
                "text": "Hello", "x": None, "y": None, "color": "white", "size": "md", "theme": "dark",
            }),
            (
                'overlay {"text": "Hi", "x": 500, "y": -5, '
                '"color": "#FF00aa", "size": "xl", "theme": "light"}',
                {"text": "Hi", "x": 99, "y": 0, "color": "#ff00aa", "size": "xl", "theme": "light"},
            ),
        ):
            self.assertEqual(parse_command(line, 100, 50), (line.split()[0], args))
        for line in ("move", "drag 1 2", "click 1 2 other", "say 3", "ask 3", 'ask "   "',
                     "wait -1", "wait 5001", "scroll 1 1 1 999", "press ctrl++q", "run command",
                     "hold ctrl+f", "clear extra", "overlay {}", 'overlay {"text": ""}',
                     'overlay {"color": "red"}',
                     'overlay {"text": "' + "a" * 1001 + '"}',
                     'overlay {"text": "ok", "color": "javascript:alert(1)"}',
                     'overlay {"text": "ok", "size": "huge"}',
                     'overlay {"text": "ok", "theme": "neon"}',
                     'overlay {"text": "ok", "x": true}',
                     'overlay {"text": "ok", "x": NaN}',
                     'overlay {"text": "ok", "y": Infinity}',
                     'overlay {"text": "ok", "unknown": 1}',
                     "press ;rm -rf", "click bad coords", "click\tbad coords",
                     "wait -0.5", "wait 5000.5", "scroll 1 1 0 100.5",
                     'type "unterminated', "type 'unterminated",
                     'type "a" then click', "type 'a' 'b'", "say 'don't'"):
            with self.assertRaises(ValueError):
                parse_command(line, 10, 10)

    def test_grammar_resilience_and_voice_overlay_prompt(self):
        lower_grammar = GRAMMAR.lower()
        self.assertIn("microphone", lower_grammar)
        self.assertIn("floating desktop", lower_grammar)
        self.assertIn("active_overlay", lower_grammar)
        self.assertIn("proactively", lower_grammar)
        self.assertIn("stuck", lower_grammar)
        self.assertIn("screen_changed", lower_grammar)
        self.assertIn("clears and replaces", lower_grammar)
        self.assertIn("previous screens vanish", lower_grammar)
        self.assertIn("pagedown", lower_grammar)
        self.assertIn("done(summary)", lower_grammar)
        self.assertIn("done(", STAGNANT_NUDGE)
        self.assertIn("ask(", STAGNANT_NUDGE)
        self.assertIn("amber", OVERLAY_COLORS)
        self.assertIn("dark", OVERLAY_COLORS)

        for line, expected in (
            ("click 640.4 380.6", ("click", {"x": 640, "y": 381, "button": "left"})),
            ("Click 10 20", ("click", {"x": 10, "y": 20, "button": "left"})),
            ("CLICK 10 20 RIGHT", ("click", {"x": 10, "y": 20, "button": "right"})),
            ("wait 250.0", ("wait", {"ms": 250})),
            ("scroll 10.2 20.8 0.0 -3.0", ("scroll", {"x": 10, "y": 21, "dx": 0, "dy": -3})),
            ("type zebras", ("type", {"text": "zebras"})),
            ("type 'zebras'", ("type", {"text": "zebras"})),
            ("say Yes, I can hear you.", ("say", {"text": "Yes, I can hear you."})),
            ("done Searched for zebras", ("done", {"text": "Searched for zebras"})),
            ('press "enter"', ("press", {"key": "enter"})),
            ("press 'enter'", ("press", {"key": "enter"})),
            ("press ctrl + l", ("press", {"key": "ctrl+l"})),
            ('press "ctrl + l"', ("press", {"key": "ctrl+l"})),
            ('overlay {"text": "Hi", "x": 640.4, "y": 380.6, "color": "amber"}', (
                "overlay",
                {"text": "Hi", "x": 640, "y": 381, "color": "amber", "size": "md", "theme": "dark"},
            )),
            ('overlay {"text": "Hi", "color": "dark", "font_size": "xl"}', (
                "overlay",
                {"text": "Hi", "x": None, "y": None, "color": "dark", "size": "xl", "theme": "dark"},
            )),
        ):
            self.assertEqual(parse_command(line, 1280, 720), expected)

        active = {
            "text": "Yes, I can hear you", "x": 120, "y": 80,
            "color": "white", "size": "md", "theme": "dark",
        }
        self.assertEqual(
            parse_command('overlay {"color": "red"}', 1280, 720, active_overlay=active),
            ("overlay", {**active, "color": "red"}),
        )
        self.assertEqual(
            parse_command('overlay {"size": "xl"}', 1280, 720, active_overlay={**active, "color": "red"}),
            ("overlay", {**active, "color": "red", "size": "xl"}),
        )
        self.assertEqual(
            parse_command('overlay {"x": null}', 1280, 720, active_overlay=active),
            ("overlay", {**active, "x": None}),
        )
        # Restating the active overlay text preserves omitted position/size/theme.
        styled = {
            "text": "Yes, I can hear you", "x": 120, "y": 80,
            "color": "white", "size": "lg", "theme": "light",
        }
        self.assertEqual(
            parse_command('overlay {"text": "Yes, I can hear you", "color": "red"}',
                          1280, 720, active_overlay=styled),
            ("overlay", {**styled, "color": "red"}),
        )
        # Huge JSON integers clamp instead of overflowing float conversion.
        huge = "1" + "0" * 310
        self.assertEqual(
            parse_command(f'overlay {{"text": "Hi", "x": {huge}, "y": -{huge}}}', 1280, 720),
            ("overlay", {"text": "Hi", "x": 1279, "y": 0, "color": "white", "size": "md", "theme": "dark"}),
        )

    def test_build_turn_prompt_screen_changed_flag(self):
        fake_session = SimpleNamespace(
            conversation_history=lambda: [], active_overlay=None, breadcrumbs=lambda: [],
        )
        meta, _ = decode_binary(frame("one", 1))
        turn0 = json.loads(build_turn_prompt(fake_session, meta, "open tab", [], [], None, None))
        self.assertNotIn("screen_changed", turn0)
        changed = json.loads(build_turn_prompt(fake_session, meta, "open tab", [], [], None, None, True))
        self.assertIs(changed["screen_changed"], True)
        unchanged = json.loads(build_turn_prompt(fake_session, meta, "open tab", [], [], None, None, False))
        self.assertIs(unchanged["screen_changed"], False)



class EngineTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        env_patch = patch.dict(os.environ, {}, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.hub = Mock()
        self.hub.runtime.db.get_setting.return_value = None
        self.sent = []
        self.ack = True
        self.command = asyncio.Event()

        async def send_json(msg):
            self.sent.append(msg)
            if msg["type"] == "drive_cmd":
                self.command.set()
                if self.ack is not None or msg["verb"] == "release":
                    self.session.ack(Ack(**msg, ok=self.ack is not False))

        device = {"socket": SimpleNamespace(send_json=send_json), "owner_id": 1}
        self.session = DriveSession(self.hub, device, Owner(owner_label="Me", device_id="d",
                                                          user_id=1), None)
        self.session.frame(*decode_binary(frame(self.session.id)))

    async def blocked_release(self):
        entered, resume = asyncio.Event(), asyncio.Event()
        physical = set()
        socket = self.session.device["socket"]
        send = socket.send_json

        async def plan(*args):
            yield 'hold ctrl\nhold shift\ndone "Finished"\n'

        async def gated(message):
            if message.get("verb") == "hold":
                physical.add(message["args"]["key"])
            if message.get("verb") == "release":
                entered.set()
                await resume.wait()
                physical.remove(message["args"]["key"])
            if message["type"] == "drive_stop":
                physical.clear()
            await send(message)

        socket.send_json = gated
        self.addCleanup(resume.set)
        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            run = asyncio.create_task(self.session.run(text="hold two modifiers"))
            await asyncio.wait_for(entered.wait(), 2)
        return run, physical, resume
