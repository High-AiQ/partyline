import asyncio
import io
import json
import os
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import FastAPI, HTTPException
from PIL import Image

from partyline.desktop_drive_commands import GRAMMAR, MAX_TURNS, OVERLAY_COLORS, parse_command
from partyline.desktop_drive_decisions import DecisionAnswer, DecisionError
from partyline.desktop_drive_events import Owner
from partyline.desktop_drive_instant import instant
from partyline.desktop_drive_protocol import Ack, Frame, UserInput, decode_binary
from partyline.desktop_drive_routes import Drive, desktop_router
from partyline.desktop_drive_session import DriveSession
from partyline.desktop_drive_stt import as_wav
from partyline.desktop_drive_tools import ToolCall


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
        self.assertIn("clears and replaces", lower_grammar)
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


class EngineTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_browser_disconnect_after_upload_aborts_stt_before_any_command(self):
        self.hub.session.return_value = self.session
        app = FastAPI()
        app.include_router(desktop_router(self.hub))
        scope = dict(type="http", method="POST", path="/api/desktop/utterance",
                     query_string=f"session_id={self.session.id}".encode(),
                     headers=[(b"content-type", b"audio/webm")],
                     state={"principal": SimpleNamespace(kind="user")})
        uploaded = False
        transcribing = asyncio.Event()
        resume = asyncio.Event()

        async def receive():
            nonlocal uploaded
            if not uploaded:
                uploaded = True
                return {"type": "http.request", "body": b"speech", "more_body": False}
            await transcribing.wait()
            resume.set()
            return {"type": "http.disconnect"}

        async def transcribe(*args, **kwargs):
            transcribing.set()
            await resume.wait()
            return "click"

        with patch("partyline.desktop_drive_loop.transcribe", transcribe):
            await asyncio.wait_for(app(scope, receive, AsyncMock()), 1)
        self.assertTrue(transcribing.is_set())
        self.assertEqual(self.session.result.status, "aborted")
        self.assertFalse(self.command.is_set())
        self.assertFalse(self.session.busy)
        self.assertEqual(self.session.status, "idle")
        self.assertTrue((await self.session.run(text="undo")).ok)

    async def test_shortcut_skips_planner_and_capture_and_handles_negative_ack(self):
        self.session.latest = None
        with patch("partyline.desktop_drive_loop.stream_plan") as plan:
            self.assertTrue((await self.session.run(text="next tab")).ok)
            self.ack = False
            self.assertEqual((await self.session.run(text="click")).status, "error")
            plan.assert_not_called()

    async def test_long_type_waits_for_each_chunk_ack(self):
        text = "a" * 249 + "🌱" + ' β\n" ' * 90
        self.ack = None
        task, result = self.session.submit(text="type " + json.dumps(text))
        self.addCleanup(task.cancel)
        chunks = []
        ids = set()
        for length in (250, 250, 200):
            await asyncio.wait_for(self.command.wait(), 1)
            self.command.clear()
            cmd = self.sent[-1]
            self.assertEqual(cmd["verb"], "type")
            self.assertEqual(set(self.session.pending), {cmd["cmd_id"]})
            self.assertNotIn(cmd["cmd_id"], ids)
            ids.add(cmd["cmd_id"])
            chunks.append(cmd["args"]["text"])
            self.assertEqual(len(chunks[-1]), length)
            self.session.ack(Ack(**cmd, ok=True))
        await asyncio.wait_for(task, 1)
        self.assertEqual("".join(chunks), text)
        self.assertEqual(result.actions, [{"verb": "type", "args": {"text": text}}])

    async def test_takeover_during_typing_stops_remaining_chunks(self):
        self.ack = None
        run = asyncio.create_task(self.session.run(text='type "' + "x" * 700 + '"'))
        await asyncio.wait_for(self.command.wait(), 1)
        first = self.sent[-1]
        await self.session.user_input(UserInput(kind="key", session_id=self.session.id))
        self.session.ack(Ack(**first, ok=True))
        result = await asyncio.wait_for(run, 1)
        self.assertTrue(result.paused_by_user)
        self.assertFalse(self.session.pending)
        self.assertEqual([m["args"]["text"] for m in self.sent if m.get("verb") == "type"], ["x" * 250])

    async def test_type_rechecks_connection_after_ack(self):
        self.hub.connected.side_effect = [True, False]
        result = await self.session.run(text='type "' + "x" * 700 + '"')
        self.assertEqual(result.status, "aborted")
        self.hub.drop.assert_called_once_with(self.session)
        self.assertEqual([m["args"]["text"] for m in self.sent if m.get("verb") == "type"], ["x" * 250])

    async def test_immediate_order_and_turn_refresh(self):
        seen = []

        async def plan(client, settings, prompt, jpeg):
            seen.append(jpeg)
            if len(seen) == 1:
                yield 'say "Here"\ncli'
                yield 'ck 21 7\n'
                self.assertEqual(self.sent[-1]["verb"], "click")
                yield 'press enter\n'
                self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"fresh")
                self.session.frame(*decode_binary(frame(self.session.id)))
            else:
                yield 'done "Finished"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            result = await self.session.run(text="choose the option")
        self.assertTrue(result.ok)
        self.assertEqual(seen, [b"jpeg", b"fresh"])
        self.assertEqual([a["verb"] for a in result.actions], ["click", "press"])
        self.assertEqual(result.said, ["Here"])
        self.assertEqual(self.sent[-1]["text"], result.summary)

    async def test_pause_and_breadcrumbs(self):
        prompts = []

        async def plan(client, settings, prompt, jpeg):
            prompts.append(json.loads(prompt))
            if len(prompts) == 1:
                yield "hold shift\nclick 5 6\n"
            else:
                yield 'done "Done"\n'

        self.ack = None
        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            task = asyncio.create_task(self.session.run(text="select a row"))
            await asyncio.wait_for(self.command.wait(), 1)
            for kind in ("click", "move", "move"):
                await self.session.user_input(UserInput(kind=kind, session_id=self.session.id, x=8, y=9))
            result = await task
            self.assertTrue(result.paused_by_user)
            self.assertEqual(self.session.status, "paused")
            self.assertEqual([m["verb"] for m in self.sent if "verb" in m], ["hold", "release"])
            self.assertTrue((await self.session.run(text="describe this point")).ok)
            points = prompts[1]["human_input"]
            self.assertEqual([p["kind"] for p in points], ["click", "move"])
            self.assertEqual([points[0]["x"], points[0]["y"]], [8, 9])
            self.assertIn("age_s", points[0])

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

    async def test_takeover_during_release_keeps_cleanup_alive(self):
        run, physical, resume = await self.blocked_release()
        for kind in ("click", "key"):
            await asyncio.wait_for(self.session.user_input(UserInput(kind=kind, session_id=self.session.id)),
                                   1)
        self.assertEqual(self.session.status, "paused")
        self.assertEqual(physical, {"ctrl", "shift"})
        self.assertEqual(self.session.held, physical)
        with self.assertRaises(HTTPException):
            self.session.submit(text="click")
        resume.set()
        result = await asyncio.wait_for(run, 1)
        self.assertTrue(result.paused_by_user)
        self.assertFalse(physical)
        self.assertFalse(self.session.held)
        self.assertEqual([m.get("verb") for m in self.sent if "verb" in m],
                         ["hold", "hold", "release", "release"])

    async def test_stop_can_preempt_blocked_release_after_pause(self):
        run, physical, _ = await self.blocked_release()
        event = UserInput(kind="click", session_id=self.session.id)
        await asyncio.wait_for(self.session.user_input(event), 1)
        await asyncio.wait_for(self.session.stop("Emergency stop", True), 1)
        self.assertFalse(physical)
        self.assertEqual(self.sent[-2]["type"], "drive_stop")
        self.assertEqual((await asyncio.wait_for(run, 1)).status, "aborted")

    async def test_cancelled_http_waiter_cannot_cancel_release(self):
        run, physical, resume = await self.blocked_release()
        run.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await run
        resume.set()
        await asyncio.wait_for(self.session.task, 1)
        self.assertFalse(physical)
        self.assertFalse(self.session.held)

    async def test_hud_followup_waits_for_confirmed_releases(self):
        run, physical, resume = await self.blocked_release()
        await self.session.pause()
        await self.session.submit_hud(text="undo")
        self.assertFalse(any(msg.get("verb") == "press" for msg in self.sent))
        resume.set()
        await asyncio.wait_for(run, 1)
        await asyncio.wait_for(self.session.task, 1)
        self.assertFalse(physical)
        self.assertEqual([m.get("verb") for m in self.sent if "verb" in m],
                         ["hold", "hold", "release", "release", "press"])

    async def test_failed_release_keeps_key_and_drops_grant(self):
        run, _, resume = await self.blocked_release()
        self.ack = False
        resume.set()
        self.assertFalse((await asyncio.wait_for(run, 1)).ok)
        self.assertEqual(self.session.held, {"ctrl", "shift"})
        self.hub.drop.assert_called_once_with(self.session)
        with self.assertRaises(HTTPException):
            self.session.submit(text="click")

    async def test_truncated_action_is_never_dispatched(self):
        async def broken_stream(*args):
            yield "cli"
            raise httpx.RemoteProtocolError("truncated")

        with patch("partyline.desktop_drive_loop.stream_plan", broken_stream), \
                patch.object(self.session, "frame_for_turn", return_value=self.session.latest) as capture:
            result = await self.session.run(text="select the option")
        self.assertEqual(result.status, "error")
        self.assertFalse(any(msg["type"] == "drive_cmd" for msg in self.sent))
        capture.assert_awaited_once()

        async def malformed_stream(*args):
            yield "cli"
            yield "ck 10"

        with patch("partyline.desktop_drive_loop.stream_plan", malformed_stream), \
                patch.object(self.session, "frame_for_turn", return_value=self.session.latest):
            result = await self.session.run(text="select the option")
        self.assertEqual(result.status, "error")
        self.assertFalse(any(msg["type"] == "drive_cmd" for msg in self.sent))

    async def test_final_done_without_trailing_newline_and_markdown_fences(self):
        async def plan(*args):
            yield '```text\nclick 10 20\ndone "Opened it"\n```'

        with patch("partyline.desktop_drive_loop.stream_plan", plan):
            result = await self.session.run(text="open item")
        self.assertTrue(result.ok)
        self.assertEqual(result.summary, "Opened it")
        self.assertEqual([a["verb"] for a in result.actions], ["click"])

        async def bare_done(*args):
            yield 'done "Finished without newline"'

        with patch("partyline.desktop_drive_loop.stream_plan", bare_done):
            result = await self.session.run(text="finish it")
        self.assertTrue(result.ok)
        self.assertEqual(result.summary, "Finished without newline")

    async def test_done_line_still_fails_if_openai_stream_is_incomplete_or_truncated(self):
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna",
            "decision_model": "local",
        })
        incomplete_sse = (
            'event: response.output_text.delta\n'
            'data: {"type":"response.output_text.delta","delta":"done \\"Done\\"\\n"}\n\n'
            'event: response.incomplete\n'
            'data: {"type":"response.incomplete"}\n\n'
        )
        truncated_sse = (
            'event: response.output_text.delta\n'
            'data: {"type":"response.output_text.delta","delta":"done \\"Done\\"\\n"}\n\n'
        )
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
            for sse in (incomplete_sse, truncated_sse):
                client = httpx.AsyncClient(
                    transport=httpx.MockTransport(lambda _r, text=sse: httpx.Response(200, text=text))
                )
                with patch("partyline.desktop_drive_loop.httpx.AsyncClient", return_value=client):
                    result = await self.session.run(text="finish cleanly")
                self.assertFalse(result.ok)
                self.assertEqual(result.status, "error")

            complete_sse = (
                'event: response.output_text.delta\n'
                'data: {"type":"response.output_text.delta","delta":"done \\"Opened it\\""}\n\n'
                'event: response.completed\n'
                'data: {"type":"response.completed"}\n\n'
            )
            client = httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=complete_sse))
            )
            with patch("partyline.desktop_drive_loop.httpx.AsyncClient", return_value=client):
                result = await self.session.run(text="finish cleanly")
            self.assertTrue(result.ok)
            self.assertEqual(result.summary, "Opened it")

    async def test_frame_for_turn_clears_changed_and_waits_for_fresh_frame(self):
        self.assertTrue(self.session.changed.is_set())
        first = await self.session.frame_for_turn(0)
        self.assertEqual(first[0].seq, 1)
        self.assertFalse(self.session.changed.is_set())

        async def deliver_later():
            await asyncio.sleep(0.02)
            self.session.frame(decode_binary(frame(self.session.id, 2))[0], b"post-action")

        delivery = asyncio.create_task(deliver_later())
        second = await self.session.frame_for_turn(1)
        await delivery
        self.assertEqual((second[0].seq, second[1]), (2, b"post-action"))
        self.assertFalse(self.session.changed.is_set())

    async def test_action_ack_is_the_frame_freshness_boundary(self):
        self.ack = None
        task = asyncio.create_task(self.session.run(text="click"))
        await asyncio.wait_for(self.command.wait(), 1)
        self.session.frame(*decode_binary(frame(self.session.id, 2)))
        self.session.ack(Ack(**self.sent[-1], ok=True))
        self.assertFalse(self.session.changed.is_set())
        # A new frame can land before the command task wakes.
        self.session.frame(*decode_binary(frame(self.session.id, 3)))
        self.assertTrue((await task).ok)
        self.assertTrue(self.session.changed.is_set())
        self.assertEqual((await self.session.frame_for_turn(1))[0].seq, 3)
        self.session.changed.clear()
        with patch.object(self.session.changed, "wait", side_effect=TimeoutError) as wait:
            self.assertEqual((await self.session.frame_for_turn(2))[0].seq, 3)
            wait.assert_awaited_once()

    async def test_limits(self):
        async def plan(*args):
            yield "move 0 0\n" * 20

        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch.object(self.session, "frame_for_turn", return_value=self.session.latest):
            result = await self.session.run(text="keep moving")
        self.assertFalse(result.ok)
        self.assertEqual(MAX_TURNS, 40)
        self.assertEqual(len(result.actions), 6 * MAX_TURNS)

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
                           prev_jpeg=None, timeout=10.0):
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
                           prev_jpeg=None, timeout=10.0):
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

    async def test_say_only_reply_succeeds_without_actions_and_deduplicates_done(self):
        async def say_only(*args):
            yield 'say "The Save button is disabled because the title is blank."\n'

        with patch("partyline.desktop_drive_loop.stream_plan", say_only):
            result = await self.session.run(text="why is Save disabled?")
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "done")
        self.assertFalse(result.needs_input)
        self.assertEqual(result.actions, [])
        self.assertEqual(result.summary, "The Save button is disabled because the title is blank.")
        self.assertEqual(self.session.status, "idle")

        async def repeated_done(*args):
            yield 'say "Done checking."\ndone "Done checking."\n'

        with patch("partyline.desktop_drive_loop.stream_plan", repeated_done):
            result2 = await self.session.run(text="check again")
        self.assertTrue(result2.ok)
        entries = [(m["role"], m["kind"], m["text"]) for m in self.session.view()["messages"]]
        self.assertEqual(entries, [
            ("user", "message", "why is Save disabled?"),
            ("assistant", "reply", "The Save button is disabled because the title is blank."),
            ("user", "message", "check again"),
            ("assistant", "reply", "Done checking."),
        ])

    async def test_distinct_long_say_done_and_say_ask_entries_are_preserved(self):
        prefix = "A" * 520

        async def distinct_long(*args):
            yield f'say {json.dumps(prefix + " first")}\n'
            yield f'say {json.dumps(prefix + " second")}\n'
            yield f'done {json.dumps(prefix + " third")}\n'

        with patch("partyline.desktop_drive_loop.stream_plan", distinct_long):
            res = await self.session.run(text="long replies")
        self.assertTrue(res.ok)
        assistant = [m for m in self.session.view()["messages"] if m["role"] == "assistant"]
        self.assertEqual(len(assistant), 3)

        async def say_then_ask(*args):
            yield 'say "Which file?"\nask "Which file?"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", say_then_ask):
            res2 = await self.session.run(text="open file")
        self.assertTrue(res2.needs_input)
        tail = [(m["role"], m["kind"], m["text"]) for m in self.session.view()["messages"][-2:]]
        self.assertEqual(tail, [
            ("assistant", "reply", "Which file?"),
            ("assistant", "question", "Which file?"),
        ])

        async def non_verbatim_done(*args):
            yield 'say "Message"\ndone "Message "\n'

        with patch("partyline.desktop_drive_loop.stream_plan", non_verbatim_done):
            res3 = await self.session.run(text="check trailing space")
        self.assertTrue(res3.ok)
        tail2 = [(m["role"], m["kind"], m["text"]) for m in self.session.view()["messages"][-2:]]
        self.assertEqual(tail2, [
            ("assistant", "reply", "Message"),
            ("assistant", "reply", "Message"),
        ])

    async def test_multi_turn_conversation_memory_and_voice_transcript(self):
        prompts = []

        async def plan(client, settings, prompt, jpeg):
            prompts.append(json.loads(prompt))
            if len(prompts) == 1:
                yield 'done "I see a settings dialog with two tabs."\n'
            else:
                yield 'say "Opening the second tab now."\n'

        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch("partyline.desktop_drive_loop.transcribe", return_value="what is on screen?"):
            first = await self.session.run(audio=b"wav-bytes", mime="audio/wav")
            second = await self.session.run(text="open the second one")
        self.assertTrue(first.ok)
        self.assertTrue(second.ok)
        self.assertEqual(prompts[0]["conversation"], [
            {"role": "user", "kind": "message", "text": "what is on screen?"},
        ])
        self.assertEqual(prompts[1]["conversation"], [
            {"role": "user", "kind": "message", "text": "what is on screen?"},
            {"role": "assistant", "kind": "reply", "text": "I see a settings dialog with two tabs."},
            {"role": "user", "kind": "message", "text": "open the second one"},
        ])
        # Rolling cap keeps last 12 entries in Hud/view and truncates overly long entries.
        for idx in range(20):
            self.session.record_chat("user", f"msg-{idx} " + "x" * 600, "message")
        recent = self.session.view()["messages"]
        self.assertEqual(len(recent), 12)
        self.assertTrue(recent[-1]["text"].endswith("…"))
        self.assertLessEqual(len(recent[-1]["text"]), 500)

    async def test_ask_returns_needs_input_and_preserves_helper_compatibility(self):
        from partyline_helper.drive_hud import HEIGHT, WIDTH, Card, render

        async def ask_plan(*args):
            yield 'ask "Which workspace should I select?"\n'

        # Legacy 1.13.0 helper (capabilities=["drive"]) gets wire status "idle" so render() never crashes.
        self.session.device["capabilities"] = ["drive"]
        with patch("partyline.desktop_drive_loop.stream_plan", ask_plan):
            result = await self.session.run(text="switch workspace")
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "needs_input")
        self.assertTrue(result.needs_input)
        self.assertEqual(result.summary, "Which workspace should I select?")
        self.assertEqual(self.session.status, "needs_input")
        self.assertEqual(self.session.view()["status"], "needs_input")
        self.assertEqual(self.session.view()["messages"][-1]["kind"], "question")
        wire_hud = self.sent[-1]
        self.assertEqual(wire_hud["status"], "idle")
        self.assertEqual(wire_hud["text"], "Which workspace should I select?")
        self.assertEqual(wire_hud["messages"][-1]["kind"], "question")
        self.assertEqual(render(Card.from_hud(wire_hud)).size, (WIDTH, HEIGHT))

        # Newer helper advertising drive_needs_input receives status="needs_input" directly.
        self.session.device["capabilities"] = ["drive", "drive_needs_input"]
        with patch("partyline.desktop_drive_loop.stream_plan", ask_plan):
            result2 = await self.session.run(text="try again")
        self.assertTrue(result2.needs_input)
        self.assertEqual(self.sent[-1]["status"], "needs_input")

    async def test_pending_ask_routes_shortcut_like_answers_through_planner(self):
        seen_prompts = []

        async def ask_plan(*args):
            yield 'ask "What title should I enter?"\n'

        async def answer_plan(client, settings, prompt, jpeg):
            seen_prompts.append(json.loads(prompt))
            yield 'done "Entered title Undo"\n'

        # Text answer matching a shortcut ("Undo") must go to the planner, not send ctrl+z.
        with patch("partyline.desktop_drive_loop.stream_plan", ask_plan):
            self.assertTrue((await self.session.run(text="set the title")).needs_input)

        # If the planner fails (e.g. HTTP 429) or cancels while answering, retrying "Undo" must
        # still route through the planner instead of firing ctrl+z.
        req = httpx.Request("POST", "https://api.openai.com/v1/responses")
        rate_limited = httpx.HTTPStatusError("429", request=req, response=httpx.Response(429, request=req))

        async def fail_429(*args):
            if False:
                yield ""
            raise rate_limited

        with patch("partyline.desktop_drive_loop.stream_plan", fail_429):
            failed = await self.session.run(text="Undo")
        self.assertFalse(failed.ok)
        self.assertEqual(failed.actions, [])
        self.assertTrue(self.session.awaiting_input)

        with patch("partyline.desktop_drive_loop.stream_plan", answer_plan):
            res = await self.session.run(text="Undo")
        self.assertTrue(res.ok)
        self.assertEqual(res.actions, [])
        self.assertEqual(seen_prompts[-1]["instruction"], "Undo")

        # Voice STT answer matching a shortcut must also route to the planner.
        with patch("partyline.desktop_drive_loop.stream_plan", ask_plan):
            self.assertTrue((await self.session.run(text="set another title")).needs_input)
        with patch("partyline.desktop_drive_loop.stream_plan", answer_plan), \
                patch("partyline.desktop_drive_loop.transcribe", return_value="Undo"):
            res_stt = await self.session.run(audio=b"wav", mime="audio/wav")
        self.assertTrue(res_stt.ok)
        self.assertEqual(res_stt.actions, [])
        self.assertEqual(seen_prompts[-1]["instruction"], "Undo")

        # HUD audio transitions status to listening before execute() starts; still routes to planner.
        with patch("partyline.desktop_drive_loop.stream_plan", ask_plan):
            self.assertTrue((await self.session.run(text="third title")).needs_input)
        with patch("partyline.desktop_drive_loop.stream_plan", answer_plan), \
                patch("partyline.desktop_drive_loop.transcribe", return_value="Undo"):
            for final in (False, True):
                meta, data = decode_binary(packet(2, b"12", session_id=self.session.id, sample_rate=16000,
                                                  channels=1, format="pcm16", final=final))
                await self.session.audio_chunk(meta, data)
            await asyncio.wait_for(self.session.task, 1)
        self.assertTrue(self.session.result.ok)
        self.assertEqual(self.session.result.actions, [])
        self.assertEqual(seen_prompts[-1]["instruction"], "Undo")

        # Once answered, normal shortcut execution resumes.
        with patch("partyline.desktop_drive_loop.stream_plan") as plan:
            normal = await self.session.run(text="Undo")
        self.assertTrue(normal.ok)
        self.assertEqual(normal.actions, [{"verb": "press", "args": {"key": "ctrl+z"}}])
        plan.assert_not_called()

    async def test_safe_specific_error_messages_never_leak_secrets(self):
        from partyline.desktop_drive_stt import VoicePresetUnavailableError

        # 1. Missing provider key.
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "anthropic:claude-haiku-5-5",
            "decision_model": "local",
        })
        res = await self.session.run(text="describe the screen")
        self.assertFalse(res.ok)
        self.assertEqual(
            res.summary,
            "Missing API key for anthropic on the server. Check Settings → Desktop Drive.",
        )
        self.assertEqual(self.session.view()["messages"][-1]["kind"], "error")

        # 2. HTTP status error from planner (must never leak API key or response body).
        req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        resp = httpx.Response(
            429,
            request=req,
            text='{"error":"rate limited sk-secret-token-999"}',
        )
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-secret-token-999"}):
            client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: resp))
            with patch("partyline.desktop_drive_loop.httpx.AsyncClient", return_value=client):
                res = await self.session.run(text="describe the screen")
        self.assertFalse(res.ok)
        self.assertEqual(
            res.summary,
            "Planner anthropic returned HTTP 429. Check the model ID and provider account.",
        )
        self.assertNotIn("sk-secret-token-999", res.summary)
        self.assertNotIn("sk-secret-token-999", json.dumps(self.sent))

        # 3. Unavailable voice preset (fixed safe reasons, never leaking raw config/device markers).
        from partyline.asr_presets import Broken
        from partyline.desktop_drive_stt import (
            VOICE_REASON_CONFIG,
            VOICE_REASON_DEVICE,
            VOICE_REASON_UNAVAILABLE,
        )
        from partyline.transcriber import Transcriber, TranscribeSettings

        bad_local = Transcriber(TranscribeSettings(device="secret-config-marker-999"))
        bad_local._installed = lambda: True
        with patch("partyline.desktop_drive_stt.shared_registry") as registry:
            registry.return_value.get.return_value = bad_local
            res = await self.session.run(audio=b"wav", mime="audio/wav")
        self.assertEqual(res.summary, f"Voice transcription failed: {VOICE_REASON_DEVICE}")
        self.assertNotIn("secret-config-marker-999", res.summary)
        self.assertNotIn("secret-config-marker-999", json.dumps(self.sent))
        self.assertNotIn("secret-config-marker-999", json.dumps(self.session.view()["messages"]))

        broken = Broken("openai-compatible", "secret-broken-marker-777")
        with patch("partyline.desktop_drive_stt.shared_registry") as registry:
            registry.return_value.get.return_value = broken
            res = await self.session.run(audio=b"wav", mime="audio/wav")
        self.assertEqual(res.summary, f"Voice transcription failed: {VOICE_REASON_CONFIG}")
        self.assertNotIn("secret-broken-marker-777", res.summary)

        with patch("partyline.desktop_drive_loop.transcribe",
                   side_effect=VoicePresetUnavailableError("raw-unmapped-secret")):
            res = await self.session.run(audio=b"wav", mime="audio/wav")
        self.assertEqual(res.summary, f"Voice transcription failed: {VOICE_REASON_UNAVAILABLE}")
        self.assertNotIn("raw-unmapped-secret", res.summary)

        with patch("partyline.desktop_drive_loop.transcribe", return_value="   "):
            res = await self.session.run(audio=b"wav", mime="audio/wav")
        self.assertEqual(res.summary, "Didn't catch any speech — try speaking a bit louder.")

        # 4. No screen frame received yet.
        self.session.latest = None
        self.session.changed.clear()
        with patch.object(self.session, "frame_for_turn", side_effect=TimeoutError):
            res = await self.session.run(text="what do you see?")
        self.assertEqual(res.summary, "No screen frame received from the helper yet.")

        # 5. Unparseable planner output.
        self.session.frame(*decode_binary(frame(self.session.id)))
        async def gibberish(*args):
            yield "click bad coords\n"

        with patch("partyline.desktop_drive_loop.stream_plan", gibberish):
            res = await self.session.run(text="click the red button")
        self.assertEqual(res.summary, "Planner reply could not be understood as desktop commands.")

        # 6. Turn limit reached.
        async def endless(*args):
            yield "move 0 0\n"

        with patch("partyline.desktop_drive_loop.stream_plan", endless), \
                patch.object(self.session, "frame_for_turn", return_value=self.session.latest):
            res = await self.session.run(text="keep trying")
        self.assertEqual(
            res.summary,
            "Reached the step limit before finishing — let me know how you want to continue.",
        )

    async def test_overlay_and_clear_directives_follow_up_state_and_auto_overlay(self):
        prompts = []

        async def overlay_only(_client, _settings, prompt, _jpeg):
            prompts.append(json.loads(prompt))
            yield (
                'overlay {"text": "Check row 4", "x": 500, "y": 20, '
                '"color": "red", "size": "lg", "theme": "light"}\n'
            )

        with patch("partyline.desktop_drive_loop.stream_plan", overlay_only):
            res = await self.session.run(text="put a note next to row 4")
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "done")
        self.assertEqual(res.actions, [])
        self.assertEqual(res.summary, "Check row 4")
        self.assertIsNone(prompts[0]["active_overlay"])
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual(len(overlays), 1)
        self.assertEqual(overlays[0], {
            "type": "drive_overlay",
            "session_id": self.session.id,
            "action": "set",
            "text": "Check row 4",
            "x": 99,
            "y": 20,
            "color": "red",
            "size": "lg",
            "theme": "light",
        })

        # Follow-up sees active_overlay in prompt and clear-only finishes cleanly.
        async def clear_only(_client, _settings, prompt, _jpeg):
            prompts.append(json.loads(prompt))
            yield "clear\n"

        with patch("partyline.desktop_drive_loop.stream_plan", clear_only):
            res = await self.session.run(text="get rid of that")
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "done")
        self.assertEqual(res.actions, [])
        self.assertEqual(prompts[1]["active_overlay"]["text"], "Check row 4")
        self.assertEqual(prompts[1]["active_overlay"]["color"], "red")
        self.assertIsNone(self.session.active_overlay)
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual(overlays[-1]["action"], "clear")

        # say + explicit overlay must NOT overwrite the custom overlay with a default auto-overlay.
        self.sent.clear()

        async def say_and_custom_overlay(_client, _settings, _prompt, _jpeg):
            yield 'say "Done"\n'
            yield 'overlay {"text": "Big Red", "color": "red", "size": "xl"}\n'
            yield 'done "Done"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", say_and_custom_overlay):
            res = await self.session.run(text="write big red")
        self.assertTrue(res.ok)
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual(len(overlays), 2)
        self.assertEqual(overlays[0]["text"], "Done")
        self.assertEqual((overlays[-1]["text"], overlays[-1]["color"], overlays[-1]["size"]),
                         ("Big Red", "red", "xl"))
        self.assertEqual(self.session.active_overlay["text"], "Big Red")

        # say-only auto-sends drive_overlay(action="set"), and ask bypasses instant shortcuts like "left".
        self.sent.clear()

        async def ask_direction(_client, _settings, _prompt, _jpeg):
            yield 'ask "Left or right?"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", ask_direction):
            res = await self.session.run(text="which side?")
        self.assertTrue(res.needs_input)
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual(len(overlays), 1)
        self.assertEqual((overlays[0]["action"], overlays[0]["text"]), ("set", "Left or right?"))

        # While awaiting_input is True, exact "left" routes to planner instead of instant shortcut!
        seen_reply = []

        async def consume_left(_client, _settings, prompt, _jpeg):
            seen_reply.append(json.loads(prompt)["instruction"])
            yield 'done "Got it, choosing left."\n'

        with patch("partyline.desktop_drive_loop.stream_plan", consume_left):
            res = await self.session.run(text="left")
        self.assertTrue(res.ok)
        self.assertEqual(seen_reply, ["left"])
        self.assertEqual([m for m in self.sent if m["type"] == "drive_cmd"], [])

        # Disconnect always sends drive_overlay(action="clear").
        self.sent.clear()
        await self.session.stop("Disconnected", True)
        self.assertTrue(any(m["type"] == "drive_overlay" and m["action"] == "clear" for m in self.sent))

    async def test_conversational_done_populates_active_overlay_for_partial_updates(self):
        async def done_reply(*args):
            yield 'done "Yes, I can hear you."\n'

        with patch("partyline.desktop_drive_loop.stream_plan", done_reply):
            res = await self.session.run(text="can you hear me?")
        self.assertTrue(res.ok)
        self.assertEqual(res.actions, [])
        self.assertIsNotNone(self.session.active_overlay)
        self.assertEqual(self.session.active_overlay["text"], "Yes, I can hear you.")
        self.assertEqual(self.session.active_overlay["color"], "white")
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual(len(overlays), 1)
        self.assertEqual((overlays[0]["action"], overlays[0]["text"]), ("set", "Yes, I can hear you."))

        # Follow-up partial overlay update inherits text/style and recolors to red, amber, and dark.
        for color in ("red", "amber", "dark"):
            self.sent.clear()

            async def recolor(*args, color=color):
                yield f'overlay {{"color": "{color}"}}\n'

            with patch("partyline.desktop_drive_loop.stream_plan", recolor):
                res = await self.session.run(text=f"change it to {color}")
            self.assertTrue(res.ok)
            self.assertEqual(self.session.active_overlay["text"], "Yes, I can hear you.")
            self.assertEqual(self.session.active_overlay["color"], color)
            overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
            self.assertEqual(len(overlays), 1)
            self.assertEqual((overlays[0]["text"], overlays[0]["color"]), ("Yes, I can hear you.", color))

    async def test_plain_text_fallback_and_invalid_action_fail_closed(self):
        async def plain_reply(*args):
            yield "Yes, I can hear you clearly.\n"

        with patch("partyline.desktop_drive_loop.stream_plan", plain_reply), \
                self.assertLogs("partyline.desktop_drive_loop", level="WARNING") as logs:
            res = await self.session.run(text="can you hear me?")
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "done")
        self.assertEqual(res.actions, [])
        self.assertEqual(res.summary, "Yes, I can hear you clearly.")
        self.assertEqual(self.session.active_overlay["text"], "Yes, I can hear you clearly.")
        self.assertTrue(any("verb='<unknown>'" in line for line in logs.output))
        self.assertFalse(any("Yes" in line or "clearly" in line for line in logs.output))

        # Resilient search turn with float coords, uppercase verb, unquoted type, quoted key, spaced combo.
        async def search_turn(*args):
            yield "Click 40.4 20.6\n"
            yield "press ctrl + l\n"
            yield "type zebras\n"
            yield 'press "enter"\n'
            yield "done Searched for zebras\n"

        with patch("partyline.desktop_drive_loop.stream_plan", search_turn):
            res = await self.session.run(text="search for zebras")
        self.assertTrue(res.ok)
        self.assertEqual(res.summary, "Searched for zebras")
        self.assertEqual(res.actions, [
            {"verb": "click", "args": {"x": 40, "y": 21, "button": "left"}},
            {"verb": "press", "args": {"key": "ctrl+l"}},
            {"verb": "type", "args": {"text": "zebras"}},
            {"verb": "press", "args": {"key": "enter"}},
        ])

        # Invalid action syntax (including tab-separated and malformed quotes) and mixed prose fail closed.
        for bad_turn in (
            "click bad coords\n",
            "click\tbad coords\n",
            'type "unterminated\n',
            'overlay {"color": "notacolor"}\n',
            "press ;rm -rf\n",
            '{"color": "red"}\n',
            "Sure, clicking now:\nclick 10 20\n",
            "click 10 20\nNow waiting for the page\n",
        ):
            async def bad_plan(*args, bad_turn=bad_turn):
                yield bad_turn

            with patch("partyline.desktop_drive_loop.stream_plan", bad_plan):
                res = await self.session.run(text="do the thing")
            self.assertFalse(res.ok, bad_turn)
            self.assertEqual(res.status, "error", bad_turn)
            self.assertEqual(
                res.summary,
                "Planner reply could not be understood as desktop commands.",
                bad_turn,
            )

    async def test_all_human_facing_replies_decisions_and_errors_update_overlay(self):
        # 1. say immediately updates the overlay mid-turn before later actions or errors.
        await self.session.set_overlay(text="Stale note")
        self.sent.clear()
        seen_mid_turn_overlay = []

        async def say_then_click_then_fail(*args):
            yield 'say "Opening the search box now"\n'
            seen_mid_turn_overlay.append(dict(self.session.active_overlay))
            yield "click 10 20\n"
            yield "click bad coords\n"

        with patch("partyline.desktop_drive_loop.stream_plan", say_then_click_then_fail):
            res = await self.session.run(text="open search")
        self.assertFalse(res.ok)
        self.assertEqual(seen_mid_turn_overlay[0]["text"], "Opening the search box now")
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual([(m["text"], m["color"]) for m in overlays], [
            ("Opening the search box now", "white"),
            ("Planner reply could not be understood as desktop commands.", "amber"),
        ])

        # 2. done after actions (>0) replaces stale overlay text.
        self.sent.clear()

        async def click_then_done(*args):
            yield 'click 10 20\ndone "I could not find the button on screen."\n'

        with patch("partyline.desktop_drive_loop.stream_plan", click_then_done):
            res = await self.session.run(text="find the button")
        self.assertTrue(res.ok)
        self.assertEqual(len(res.actions), 1)
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual([(m["text"], m["color"]) for m in overlays], [
            ("I could not find the button on screen.", "white"),
        ])

        # 3. say detailed explanation + generic done "Done" preserves the detailed explanation.
        self.sent.clear()

        async def say_then_generic_done(*args):
            yield 'say "Detailed explanation of the result"\nclick 10 20\ndone "Done"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", say_then_generic_done):
            res = await self.session.run(text="explain and finish")
        self.assertTrue(res.ok)
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual([m["text"] for m in overlays], ["Detailed explanation of the result"])
        self.assertEqual(self.session.active_overlay["text"], "Detailed explanation of the result")

        # 4. verdict.step_done (turn-start and mid-turn) replaces stale overlay text.
        self.hub.runtime.db.get_setting.return_value = json.dumps({
            "planner_model": "openai:gpt-6-luna",
            "decision_model": "openai:gpt-6-luna",
        })
        await self.session.set_overlay(text="Old stale overlay")
        self.sent.clear()

        async def one_click(*args):
            yield "click 10 20\n"
            self.session.frame(decode_binary(frame(self.session.id, 10))[0], b"after-step")

        async def decide_done(*args, **kwargs):
            return {"step_done": DecisionAnswer(True, 0.95)}

        with patch("partyline.desktop_drive_loop.stream_plan", one_click), \
                patch("partyline.desktop_drive_decisions.ask_decisions", decide_done):
            res = await self.session.run(text="submit form")
        self.assertTrue(res.ok)
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual([m["text"] for m in overlays], ["Done"])
        self.assertEqual(self.session.active_overlay["text"], "Done")

        # Mid-turn verdict.step_done preserves detailed say when verdict summary is generic "Done".
        self.sent.clear()

        async def say_then_two_clicks(*args):
            yield 'say "Submitting form now"\nclick 10 20\n'
            self.session.frame(decode_binary(frame(self.session.id, 11))[0], b"mid-done")
            yield "click 20 30\n"

        with patch("partyline.desktop_drive_loop.stream_plan", say_then_two_clicks), \
                patch("partyline.desktop_drive_decisions.ask_decisions", decide_done):
            res = await self.session.run(text="submit again")
        self.assertTrue(res.ok)
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual([m["text"] for m in overlays], ["Submitting form now"])

        # 5. Simulated timeout and step-limit errors replace stale overlay text with amber overlay.
        self.hub.runtime.db.get_setting.return_value = None
        await self.session.set_overlay(text="Stale text before timeout")
        self.sent.clear()

        async def timed_out_plan(*args):
            if False:
                yield ""
            raise TimeoutError

        with patch("partyline.desktop_drive_loop.stream_plan", timed_out_plan):
            res = await self.session.run(text="wait forever")
        self.assertEqual(res.status, "timeout")
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual([(m["text"], m["color"]) for m in overlays], [
            ("Desktop drive timed out", "amber"),
        ])

        await self.session.set_overlay(text="Stale text before step limit")
        self.sent.clear()

        async def endless_move(*args):
            yield "move 0 0\n"

        with patch("partyline.desktop_drive_loop.stream_plan", endless_move), \
                patch.object(self.session, "frame_for_turn", return_value=self.session.latest):
            res = await self.session.run(text="keep moving")
        self.assertEqual(res.status, "error")
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual([(m["text"], m["color"]) for m in overlays], [(
            "Reached the step limit before finishing — let me know how you want to continue.",
            "amber",
        )])

        # 6. Instant shortcut clears stale overlay with "Done".
        await self.session.set_overlay(text="Stale text before shortcut")
        self.sent.clear()
        res = await self.session.run(text="enter")
        self.assertTrue(res.ok)
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual([m["text"] for m in overlays], ["Done"])
        self.assertEqual(self.session.active_overlay["text"], "Done")

        # 7. Explicit overlay followed by a different ask shows the question; matching overlay keeps style.
        self.sent.clear()

        async def overlay_then_different_ask(*args):
            yield 'overlay {"text": "Earlier note", "color": "amber"}\n'
            yield 'ask "Should I continue?"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", overlay_then_different_ask):
            res = await self.session.run(text="check and confirm")
        self.assertTrue(res.needs_input)
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual([m["text"] for m in overlays], ["Earlier note", "Should I continue?"])
        self.assertEqual(self.session.active_overlay["text"], "Should I continue?")

        self.session.awaiting_input = False
        self.sent.clear()

        async def overlay_then_matching_ask(*args):
            yield 'overlay {"text": "Should I continue?", "color": "amber"}\n'
            yield 'ask "Should I continue?"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", overlay_then_matching_ask):
            res = await self.session.run(text="confirm styled")
        self.assertTrue(res.needs_input)
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual([(m["text"], m["color"]) for m in overlays], [("Should I continue?", "amber")])

    async def test_timeouts_and_active_prompt_rules(self):
        import inspect
        from pydantic import ValidationError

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
        real_jpeg = buf.getvalue()
        self.session.latest = None
        self.session.frame(
            Frame(session_id=self.session.id, seq=10, width=640, height=480,
                  monitor_left=0, monitor_top=0, monitor_width=640, monitor_height=480, ts=2.0),
            real_jpeg,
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
        self.assertNotIn("zoom_region", calls[0][0])
        self.assertIsNotNone(calls[1][1])
        self.assertEqual(calls[1][2], {"x": 220, "y": 160, "width": 200, "height": 160,
                                       "image_width": 640, "image_height": 480})
        self.assertEqual(calls[1][0]["zoom_region"], calls[1][2])
        with Image.open(io.BytesIO(calls[1][1])) as cropped:
            self.assertEqual(cropped.size, (200, 160))
        # Zoom image is only sent for the immediately following turn.
        self.assertIsNone(calls[2][1])
        self.assertNotIn("zoom_region", calls[2][0])
        self.assertTrue(any(m.get("type") == "drive_hud" and m.get("text") == "Zooming" for m in self.sent))

        # Corrupt JPEG during zoom fails cleanly with a safe message.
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
        # Overlay was NOT replaced during the note-only turn (only at final done).
        overlays = [m for m in self.sent if m["type"] == "drive_overlay"]
        self.assertEqual([m["text"] for m in overlays], ["Applied noted items"])

        # Endless note-only turns stop after the 3-turn idle meta cap.
        note_turns = 0

        async def endless_notes(*args, **kwargs):
            nonlocal note_turns
            note_turns += 1
            yield ToolCall("note", {"text": f"loop-{note_turns}"})

        with patch("partyline.desktop_drive_loop.stream_plan", endless_notes):
            capped = await self.session.run(text="keep noting")
        self.assertFalse(capped.ok)
        self.assertEqual(note_turns, 3)

    async def test_say_only_continuation_nudge_acts_or_stops_cleanly(self):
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
        self.assertNotIn("continuation_nudge", prompts[0])
        self.assertIn("Execute the desktop actions now", prompts[1]["continuation_nudge"])
        self.assertEqual(res.actions, [{"verb": "click", "args": {"x": 30, "y": 20, "button": "left"}}])
        self.assertEqual(res.summary, "Brought the document forward.")

        # If the model still emits say-only on the nudged turn, finish cleanly after 1 nudge.
        nudge_turns = []

        async def narrate_twice(client, settings, prompt, jpeg, **kwargs):
            nudge_turns.append(json.loads(prompt))
            yield ToolCall("say", {"text": "The button is greyed out."})

        with patch("partyline.desktop_drive_loop.stream_plan", narrate_twice):
            res2 = await self.session.run(text="why is it disabled?")
        self.assertTrue(res2.ok)
        self.assertEqual(len(nudge_turns), 2)
        self.assertEqual(res2.actions, [])
        self.assertEqual(res2.summary, "The button is greyed out.")

        # say-only followed by a nudged note-only turn returns spoken summary without a 3rd turn.
        note_after_say = []

        async def say_then_note(client, settings, prompt, jpeg, **kwargs):
            note_after_say.append(json.loads(prompt))
            if len(note_after_say) == 1:
                yield ToolCall("say", {"text": "Checking the panel."})
            else:
                yield ToolCall("note", {"text": "noted detail"})

        with patch("partyline.desktop_drive_loop.stream_plan", say_then_note):
            res3 = await self.session.run(text="check panel status")
        self.assertTrue(res3.ok)
        self.assertEqual(len(note_after_say), 2)
        self.assertEqual(res3.actions, [])
        self.assertEqual(res3.summary, "Checking the panel.")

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
