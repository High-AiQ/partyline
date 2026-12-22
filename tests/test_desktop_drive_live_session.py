"""Live Multimodal session: fake WebSockets for OpenAI Realtime and Gemini Live."""

import asyncio
import base64
import json
import os
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from partyline.desktop_drive_audio_stream import SessionAudioBridge, create_realtime_stream
from partyline.desktop_drive_live_session import (
    LiveMultimodalSession, execute_live_tool, is_live_multimodal_model, live_callbacks, live_steer,
    live_tools, realtime_ready)
from partyline.desktop_drive_realtime_stt import RealtimeTranscriptionStream
from partyline.desktop_drive_settings import DriveSettings
from partyline.desktop_drive_stt import RealtimeSTTError

OPENAI = SimpleNamespace(realtime_stt_model="openai:gpt-realtime-2.1")
GEMINI = SimpleNamespace(realtime_stt_model="gemini:gemini-live-duplex-1")


def pcm(samples: int = 160) -> bytes:
    return struct.pack(f"<{samples}h", *([4000] * samples))


async def settle(times: int = 30) -> None:
    for _ in range(times):
        await asyncio.sleep(0)


class FakeWS:
    def __init__(self):
        self.sent, self.closed, self.incoming = [], False, asyncio.Queue()

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    def push(self, event):
        self.incoming.put_nowait(json.dumps(event))

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.incoming.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def close(self):
        self.closed = True
        self.incoming.put_nowait(None)

    def of(self, key):
        return [m for m in self.sent if key in m or m.get("type") == key]


class FakeClock:
    now = 100.0

    def __call__(self):
        return self.now


class FakeDriveSession:
    """Just enough DriveSession for the audio bridge and live tool execution."""

    def __init__(self, *, busy=False, model="off"):
        self.id, self.stopped, self.awaiting_input = "abcdef123456", False, False
        self.status, self.text, self.caption = "idle", "", ""
        self.db, self.device, self.hub = Mock(), {"owner_id": 1}, Mock()
        self.db.get_setting.return_value = DriveSettings(realtime_stt_model=model).model_dump_json()
        self.latest = SimpleNamespace(seq=1, width=1920, height=1080), b"jpeg"
        self.latest = (self.latest[0], b"jpeg")
        self.active_overlay, self.task = None, None
        self.record_usage, self.conversation_history = Mock(), Mock(return_value=[])
        self.command, self.set_overlay, self.clear_overlay = AsyncMock(), AsyncMock(), AsyncMock()
        self.submit_hud, self.hud, self.set_caption = AsyncMock(), AsyncMock(), AsyncMock()
        self.pause = AsyncMock(side_effect=self._finish_task)
        if busy:
            self.task = asyncio.get_running_loop().create_future()

    async def _finish_task(self):
        if self.task is not None and not self.task.done():
            self.task.set_result(None)

    @property
    def busy(self):
        return self.task is not None and not self.task.done()


def make_live(settings, ws, **kw):
    seen = {}

    async def connect(uri, **kwargs):
        seen.update(uri=uri, **kwargs)
        return ws

    kw.setdefault("on_partial", AsyncMock())
    return LiveMultimodalSession(settings, connect=connect, **kw), seen


class ModelAndToolsTests(unittest.TestCase):
    def test_model_detection_and_tool_schemas(self):
        for model in ("openai:gpt-realtime-2.1", "gemini:gemini-live-duplex-1", "gemini:gemini-live-1",
                      "openai:gpt-realtime-3", "gemini:gemini-live-x"):
            self.assertTrue(is_live_multimodal_model(model), model)
        for model in ("off", "fake", "openai:gpt-4o-transcribe", "openai-compatible:x", None):
            self.assertFalse(is_live_multimodal_model(model), model)
        openai = {t["name"] for t in live_tools("openai")}
        gemini = {d["name"] for d in live_tools("gemini")[0]["functionDeclarations"]}
        self.assertEqual(openai, gemini)
        self.assertTrue({"click", "press_key", "realtime_mode", "steer"} <= openai)
        self.assertNotIn("zoom", openai)

    def test_ready_and_factory_dispatch(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "g"}, clear=True):
            self.assertTrue(realtime_ready(GEMINI))
            self.assertFalse(realtime_ready(OPENAI))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "o"}, clear=True):
            self.assertTrue(realtime_ready(OPENAI))
            self.assertTrue(realtime_ready(DriveSettings(realtime_stt_model="openai:gpt-4o-transcribe")))
        callbacks = dict(on_partial=Mock(), on_final=Mock())
        self.assertIsInstance(create_realtime_stream(OPENAI, **callbacks), LiveMultimodalSession)
        self.assertIsInstance(create_realtime_stream(GEMINI, **callbacks), LiveMultimodalSession)
        stt = DriveSettings(realtime_stt_model="openai:gpt-4o-transcribe")
        self.assertIsInstance(create_realtime_stream(stt, **callbacks), RealtimeTranscriptionStream)
        self.assertEqual(live_callbacks(Mock(), stt, 1), {})


class OpenAILiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, {"OPENAI_API_KEY": "sk-live"}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.ws, self.clock, self.frame = FakeWS(), FakeClock(), [None]
        self.on_partial, self.on_final = AsyncMock(), AsyncMock()
        self.on_barge_in, self.on_error = AsyncMock(), AsyncMock()
        self.on_tool = AsyncMock(return_value={"ok": True, "clicked": 1})
        self.live, self.seen = make_live(
            OPENAI, self.ws, on_partial=self.on_partial, on_final=self.on_final, on_error=self.on_error,
            on_barge_in=self.on_barge_in, on_tool_call=self.on_tool, get_frame=lambda: self.frame[0],
            clock=self.clock)
        await self.live.start()
        self.addAsyncCleanup(self.live.close)

    async def test_setup_session_update(self):
        self.assertEqual(self.seen["uri"], "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1")
        self.assertEqual(self.seen["additional_headers"], {"Authorization": "Bearer sk-live"})
        update = self.ws.sent[0]
        self.assertEqual(update["type"], "session.update")
        session = update["session"]
        self.assertEqual(session["model"], "gpt-realtime-2.1")
        self.assertEqual(session["reasoning_effort"], "low")
        self.assertEqual(session["audio"]["input"]["format"], {"type": "audio/pcm", "rate": 24000})
        self.assertEqual(session["audio"]["input"]["turn_detection"]["type"], "semantic_vad")
        names = {t["name"] for t in session["tools"]}
        self.assertTrue({"click", "steer", "realtime_mode"} <= names)

    async def test_streams_audio_and_throttled_frames(self):
        meta = SimpleNamespace(seq=1)
        self.frame[0] = (meta, b"JPEG1")
        await self.live.send_audio(pcm(), 24000, 1)
        append = self.ws.of("input_audio_buffer.append")
        self.assertEqual(len(base64.b64decode(append[0]["audio"])), 320)
        images = self.ws.of("conversation.item.create")
        self.assertEqual(len(images), 1)
        part = images[0]["item"]["content"][0]
        self.assertEqual(part["type"], "input_image")
        self.assertEqual(part["image_url"], "data:image/jpeg;base64," + base64.b64encode(b"JPEG1").decode())
        await self.live.send_audio(pcm(), 24000, 1)  # Same seq: no repeat.
        self.frame[0] = (SimpleNamespace(seq=2), b"JPEG2")
        await self.live.send_audio(pcm(), 24000, 1)  # New seq but inside the throttle window.
        self.assertEqual(len(self.ws.of("conversation.item.create")), 1)
        self.clock.now += 1.0
        await self.live.send_audio(pcm(), 24000, 1)
        self.assertEqual(len(self.ws.of("conversation.item.create")), 2)
        self.assertEqual(len(self.ws.of("input_audio_buffer.append")), 4)
        await self.live.send_audio(b"", 24000, 1, final=True)
        self.assertEqual(len(self.ws.of("input_audio_buffer.append")), 4)

    async def test_resamples_16k_input_to_24k(self):
        await self.live.send_audio(pcm(160), 16000, 1)
        self.assertEqual(len(base64.b64decode(self.ws.of("input_audio_buffer.append")[0]["audio"])), 480)

    async def test_tool_call_round_trip(self):
        self.ws.push({"type": "response.function_call_arguments.done", "call_id": "call_1",
                      "name": "click", "arguments": json.dumps({"x": 5, "y": 6})})
        await settle()
        self.on_tool.assert_awaited_once_with("click", {"x": 5, "y": 6})
        output = self.ws.of("conversation.item.create")[0]["item"]
        self.assertEqual((output["type"], output["call_id"]), ("function_call_output", "call_1"))
        self.assertEqual(json.loads(output["output"]), {"ok": True, "clicked": 1})
        self.assertEqual(self.ws.sent[-1], {"type": "response.create"})

    async def test_tool_failure_is_reported_to_the_model(self):
        self.on_tool.side_effect = ValueError("bad coordinates")
        self.ws.push({"type": "response.function_call_arguments.done", "call_id": "c2",
                      "name": "click", "arguments": "{}"})
        await settle()
        output = json.loads(self.ws.of("conversation.item.create")[0]["item"]["output"])
        self.assertEqual(output, {"ok": False, "error": "bad coordinates"})

    async def test_transcript_deltas_and_speech_barge_in(self):
        self.ws.push({"type": "input_audio_buffer.speech_started"})
        self.ws.push({"type": "conversation.item.input_audio_transcription.delta", "delta": "go "})
        self.ws.push({"type": "conversation.item.input_audio_transcription.delta", "delta": "left"})
        self.ws.push({"type": "conversation.item.input_audio_transcription.completed",
                      "transcript": "go left"})
        await settle()
        self.on_barge_in.assert_awaited_once()
        self.assertEqual([c.args[0] for c in self.on_partial.await_args_list], ["go ", "go left"])
        self.on_final.assert_awaited_once_with("go left")
        self.assertEqual(self.live.partial, "")

    async def test_connection_loss_and_server_error_report_once(self):
        self.ws.push({"type": "error", "error": {"message": "rate limited"}})
        await settle()
        self.on_error.assert_awaited_once_with("rate limited")
        await self.ws.close()  # Remote hang-up while open.
        await settle()
        self.assertEqual(self.on_error.await_args.args[0], "Live session closed.")

    async def test_close_is_idempotent_and_reports_usage(self):
        usage = Mock()
        live, _ = make_live(OPENAI, FakeWS(), on_usage=usage)
        await live.start()
        await live.send_audio(pcm(2400), 24000, 1)
        await live.close()
        await live.close()
        usage.assert_called_once()
        self.assertTrue(live.closed)
        self.assertIsNone(live.ws)

    async def test_missing_key_and_connect_failure(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RealtimeSTTError) as ctx:
                await LiveMultimodalSession(OPENAI, on_partial=Mock()).start()
        self.assertIn("Missing API key", str(ctx.exception))

        async def boom(uri, **kw):
            raise OSError("refused sk-live")

        with self.assertRaises(RealtimeSTTError) as ctx:
            await LiveMultimodalSession(OPENAI, on_partial=Mock(), connect=boom).start()
        self.assertNotIn("sk-live", str(ctx.exception))


class GeminiLiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        env = patch.dict(os.environ, {"GEMINI_API_KEY": "gem-key"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.ws, self.clock = FakeWS(), FakeClock()
        self.on_partial, self.on_final = AsyncMock(), AsyncMock()
        self.on_barge_in, self.on_error = AsyncMock(), AsyncMock()
        self.on_tool = AsyncMock(return_value={"ok": True})
        self.frame = (SimpleNamespace(seq=3), b"JPEG")
        self.live, self.seen = make_live(
            GEMINI, self.ws, on_partial=self.on_partial, on_final=self.on_final, on_error=self.on_error,
            on_barge_in=self.on_barge_in, on_tool_call=self.on_tool, get_frame=lambda: self.frame,
            clock=self.clock)
        await self.live.start()
        self.addAsyncCleanup(self.live.close)

    async def test_setup_message(self):
        self.assertEqual(self.seen["uri"], (
            "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta."
            "GenerativeService.BidiGenerateContent?key=gem-key"))
        setup = self.ws.sent[0]["setup"]
        self.assertEqual(setup["model"], "models/gemini-live-duplex-1")
        self.assertIn("systemInstruction", setup)
        names = {d["name"] for d in setup["tools"][0]["functionDeclarations"]}
        self.assertTrue({"click", "steer", "realtime_mode"} <= names)

    async def test_streams_16k_audio_and_jpeg_frames(self):
        await self.live.send_audio(pcm(160), 16000, 1)
        chunks = [m["realtimeInput"]["mediaChunks"][0] for m in self.ws.of("realtimeInput")]
        self.assertEqual(chunks[0]["mimeType"], "audio/pcm;rate=16000")
        self.assertEqual(base64.b64decode(chunks[0]["data"]), pcm(160))
        self.assertEqual(chunks[1]["mimeType"], "image/jpeg")
        self.assertEqual(base64.b64decode(chunks[1]["data"]), b"JPEG")
        await self.live.send_audio(pcm(160), 16000, 1)
        self.assertEqual(len(self.ws.of("realtimeInput")), 3)  # Frame seq unchanged.

    async def test_tool_call_round_trip(self):
        self.ws.push({"toolCall": {"functionCalls": [
            {"id": "t1", "name": "press_key", "args": {"key": "enter"}},
            {"id": "t2", "name": "steer", "args": {"text": "left"}}]}})
        await settle()
        self.assertEqual([c.args for c in self.on_tool.await_args_list],
                         [("press_key", {"key": "enter"}), ("steer", {"text": "left"})])
        replies = [m["toolResponse"]["functionResponses"][0] for m in self.ws.of("toolResponse")]
        self.assertEqual([r["id"] for r in replies], ["t1", "t2"])
        self.assertEqual(replies[0], {"id": "t1", "name": "press_key", "response": {"ok": True}})

    async def test_interrupted_is_native_barge_in_and_turns_finish(self):
        self.ws.push({"serverContent": {"inputTranscription": {"text": "stop "}}})
        self.ws.push({"serverContent": {"interrupted": True}})
        self.ws.push({"serverContent": {"inputTranscription": {"text": "now"}}})
        self.ws.push({"serverContent": {"turnComplete": True}})
        await settle()
        self.on_barge_in.assert_awaited_once()
        self.assertEqual([c.args[0] for c in self.on_partial.await_args_list], ["stop ", "now"])
        self.on_final.assert_awaited_once_with("now")

    async def test_hang_up_reports_connection_lost_not_when_closed_by_us(self):
        await self.ws.close()
        await settle()
        self.on_error.assert_awaited_once_with("Live session closed.")
        live, _ = make_live(GEMINI, FakeWS(), on_error=self.on_error)
        await live.start()
        await live.close()
        await settle()
        self.on_error.assert_awaited_once()


class ExecuteLiveToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_tools_run_against_the_drive_session(self):
        s = FakeDriveSession()
        self.assertEqual(await execute_live_tool(s, "click", {"x": 10, "y": 20}), {"ok": True})
        s.command.assert_awaited_once_with("click", {"x": 10, "y": 20, "button": "left"})
        await execute_live_tool(s, "say", {"text": "On it"})
        s.set_overlay.assert_awaited_once_with(text="On it")
        await execute_live_tool(s, "clear_overlay", {})
        s.clear_overlay.assert_awaited_once()
        await execute_live_tool(s, "ask", {"text": "Which one?"})
        self.assertTrue(s.awaiting_input)
        with self.assertRaises(ValueError):
            await execute_live_tool(s, "click", {"x": 99999, "y": "bad"})

    async def test_realtime_mode_hands_off_to_the_planner_and_pause_stops(self):
        s = FakeDriveSession()
        await execute_live_tool(s, "realtime_mode", {"enabled": True, "goal": "find doom"})
        s.submit_hud.assert_awaited_once_with(text="find doom", hands_free=False)
        s.pause.assert_not_awaited()
        await execute_live_tool(s, "realtime_mode", {"enabled": False})
        s.pause.assert_awaited_once()

    async def test_steer_prefers_live_steer_and_falls_back_to_planner(self):
        s = FakeDriveSession(busy=True)
        await execute_live_tool(s, "steer", {"text": "higher"})
        s.submit_hud.assert_awaited_once_with(text="higher", hands_free=False)
        s.submit_hud.reset_mock()
        s.realtime_active, s.steer = True, AsyncMock()
        self.assertIsNotNone(live_steer(s))
        await execute_live_tool(s, "steer", {"text": "higher"})
        s.steer.assert_awaited_once_with("higher")
        s.submit_hud.assert_not_awaited()
        s.pause.assert_not_awaited()


class BridgeWiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_bridge_opens_live_session_and_executes_tools_without_stt(self):
        ws = FakeWS()
        session = FakeDriveSession(model="openai:gpt-realtime-2.1")
        bridge = SessionAudioBridge(session)

        async def connect(uri, **kwargs):
            return ws

        meta = SimpleNamespace(sample_rate=24000, channels=1, final=False, cancel=False)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk"}, clear=True), \
                patch("partyline.desktop_drive_live_session.websockets.connect", connect), \
                patch("partyline.desktop_drive_audio_stream.evaluate_addressed", AsyncMock()) as judge:
            await bridge.handle_chunk(meta, pcm())
            for _ in range(50):
                if ws.of("input_audio_buffer.append"):
                    break
                await asyncio.sleep(0)
            self.assertIsInstance(bridge.stream, LiveMultimodalSession)
            self.assertTrue(ws.of("input_audio_buffer.append"))
            ws.push({"type": "response.function_call_arguments.done", "call_id": "c",
                     "name": "press_key", "arguments": json.dumps({"key": "enter"})})
            ws.push({"type": "conversation.item.input_audio_transcription.delta", "delta": "enter"})
            ws.push({"type": "conversation.item.input_audio_transcription.completed", "transcript": "enter"})
            await settle()
            session.command.assert_awaited_once_with("press", {"key": "enter"})
            session.set_caption.assert_any_await("enter")
            judge.assert_not_awaited()
            session.submit_hud.assert_not_awaited()
            await bridge.close()
        self.assertTrue(ws.closed)

    async def test_live_final_stop_pauses_without_a_planner_turn(self):
        session = FakeDriveSession(busy=True, model="openai:gpt-realtime-2.1")
        callbacks = live_callbacks(SessionAudioBridge(session), DriveSettings.load(session.db, 1), 0)
        await callbacks["on_final"]("Stop!")
        session.pause.assert_awaited_once()
        session.submit_hud.assert_not_awaited()
        self.assertIs(callbacks["get_frame"](), session.latest)
        busy = FakeDriveSession(busy=True, model="openai:gpt-realtime-2.1")
        await live_callbacks(SessionAudioBridge(busy), DriveSettings.load(busy.db, 1), 0)["on_barge_in"]()
        busy.hud.assert_not_awaited()  # Busy: never disturb the running action's HUD.
        idle = FakeDriveSession(model="openai:gpt-realtime-2.1")
        await live_callbacks(SessionAudioBridge(idle), DriveSettings.load(idle.db, 1), 0)["on_barge_in"]()
        idle.hud.assert_awaited_once_with("listening", "Listening")
