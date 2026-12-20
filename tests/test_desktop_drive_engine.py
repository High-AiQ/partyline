import asyncio
import io
import json
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException

from partyline.desktop_drive_commands import parse_command
from partyline.desktop_drive_events import Owner
from partyline.desktop_drive_instant import instant
from partyline.desktop_drive_protocol import Ack, Frame, UserInput, decode_binary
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

    def test_instant(self):
        for phrase, key in (("previous tab", "ctrl+shift+tab"), ("Next tab.", "ctrl+tab"),
                            ("page up", "pageup"), ("scroll down page", "pagedown"), ("reload", "ctrl+r"),
                            ("go back", "alt+left"), ("go forward", "alt+right"), ("undo", "ctrl+z"),
                            ("press CTRL+V", "ctrl+v"), ("zoom in", "ctrl+="), ("zoom out", "ctrl+-"),
                            ("refresh", "ctrl+r"), ("find", "ctrl+f")):
            self.assertEqual(instant(phrase), ("press", {"key": key}))
        self.assertEqual(instant("double click"), ("double", {}))
        self.assertEqual(instant("click"), ("click", {"button": "left"}))
        self.assertEqual(instant("right click"), ("click", {"button": "right"}))
        self.assertEqual(instant('type "Hi  there"'), ("type", {"text": "Hi  there"}))
        self.assertEqual(instant("scroll down 4"), ("scroll", {"dx": 0, "dy": -4}))
        self.assertEqual(instant("scroll up")[1]["dy"], 3)
        for phrase in ("click then reload", "press a and b", 'type "a" then click', "click the title",
                       "scroll up 999", "type unquoted", "find it"):
            self.assertIsNone(instant(phrase))

    def test_grammar(self):
        for line, args in (
            ("move -2 100", {"x": 0, "y": 49}), ("double 1 2", {"x": 1, "y": 2}),
            ("drag 1 2 3 -4", {"x1": 1, "y1": 2, "x2": 3, "y2": 0}),
            ("click 100 50 middle", {"x": 99, "y": 49, "button": "middle"}),
            ("scroll 5 6 -2 4", {"x": 5, "y": 6, "dx": -2, "dy": 4}),
            ("hold ctrl", {"key": "ctrl"}), ("release ctrl", {"key": "ctrl"}), ("wait 40", {"ms": 40}),
        ):
            self.assertEqual(parse_command(line, 100, 50), (line.split()[0], args))
        for line in ("move", "drag 1 2", "click 1 2 other", "say 3", "wait -1", "wait 5001",
                     "scroll 1 1 1 999", "press ctrl++q", "run command", "hold ctrl+f"):
            with self.assertRaises(ValueError):
                parse_command(line, 10, 10)


class EngineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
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
        async def plan(*args):
            yield "cli"
            yield "ck 10 1"

        with patch("partyline.desktop_drive_loop.stream_plan", plan), \
                patch.object(self.session, "frame_for_turn", return_value=self.session.latest) as capture:
            result = await self.session.run(text="select the option")
        self.assertEqual(result.status, "error")
        self.assertFalse(any(msg["type"] == "drive_cmd" for msg in self.sent))
        capture.assert_awaited_once()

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
        self.assertEqual(len(result.actions), 6 * 12)
