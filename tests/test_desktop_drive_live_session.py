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
from partyline.desktop_drive_events import Owner
from partyline.desktop_drive_instant import (
    execute_live_tool, is_stop_command, live_steer, open_live, release_live, stop_driving)
from partyline.desktop_drive_live_session import (
    LiveMultimodalSession, is_live_multimodal_model, live_callbacks, live_tools, realtime_ready)
from partyline.desktop_drive_protocol import Ack, decode_binary
from partyline.desktop_drive_session import DriveSession
from partyline.desktop_drive_realtime_stt import RealtimeTranscriptionStream
from partyline.desktop_drive_settings import DriveSettings
from partyline.desktop_drive_tools import validate_tool_call
from partyline.desktop_drive_stt import RealtimeSTTError
from tests.test_desktop_drive_engine import frame

OPENAI = SimpleNamespace(realtime_stt_model="openai:gpt-realtime-2.1")
GEMINI = SimpleNamespace(realtime_stt_model="gemini:gemini-live-1")
DUPLEX = SimpleNamespace(realtime_stt_model="gemini:gemini-live-duplex-1")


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
        self.active_overlay, self.task, self.held = None, None, set()
        self.release_keys = AsyncMock()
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


class StopCommandTests(unittest.TestCase):
    def test_natural_short_stop_phrases_are_stops(self):
        for phrase in ("Stop moving", "stop scrolling", "Stop clicking.", "stop playing", "Stop typing!",
                       "Please stop", "please stop moving", "Stop that", "Stop now", "stop it now",
                       "stop everything", "Freeze", "stop"):
            self.assertTrue(is_stop_command(phrase), phrase)

    def test_stop_directives_and_other_text_are_not_stops(self):
        for phrase in ("stop at the bottom", "find the stop sign", "don't stop", "stop at the next heading",
                       "stop by the website", "stop light", "stop scrolling at the footer", "freeze frame",
                       "please", "stop moving the mouse to the left", "Please stop moving now",
                       "please stop scrolling now"):
            self.assertFalse(is_stop_command(phrase), phrase)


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
        self.assertTrue({"set_keys", "key_burst", "move_relative"} <= openai)
        names = [t["name"] for t in live_tools("openai")]
        decls = live_tools("gemini")[0]["functionDeclarations"]
        for listed in (names, [d["name"] for d in decls]):
            self.assertEqual(listed.count("realtime_mode"), 1)
            self.assertEqual(len(listed), len(set(listed)))
        mode = next(t for t in live_tools("openai") if t["name"] == "realtime_mode")
        self.assertEqual(set(mode["parameters"]["properties"]), {"enabled", "objective"})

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
        self.assertEqual(session["reasoning"], {"effort": "low"})
        self.assertIn("transcription", session["audio"]["input"])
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
        self.ws.push({"type": "response.done", "response": {"id": None, "status": "completed"}})
        await settle()
        self.on_tool.assert_awaited_once_with("click", {"x": 5, "y": 6})
        output = self.ws.of("conversation.item.create")[0]["item"]
        self.assertEqual((output["type"], output["call_id"]), ("function_call_output", "call_1"))
        self.assertEqual(json.loads(output["output"]), {"ok": True, "clicked": 1})
        self.assertEqual(self.ws.sent[-1], {"type": "response.create"})

    async def test_response_create_waits_for_active_response_and_all_parallel_tools(self):
        gate = asyncio.Event()

        async def slow_tool(name, args):
            if name == "wait":
                await gate.wait()
            return {"ok": True}

        self.on_tool.side_effect = slow_tool
        self.ws.push({"type": "response.created"})
        for call_id, name in (("a", "press_key"), ("b", "wait")):
            self.ws.push({"type": "response.function_call_arguments.done", "call_id": call_id,
                          "response_id": "r1", "name": name, "arguments": "{}"})
        self.ws.push({"type": "response.done", "response": {"id": "r1", "status": "completed"}})
        self.ws.push({"type": "response.created"})  # The follow-up response is already running.
        await settle()
        self.assertEqual(len(self.ws.of("conversation.item.create")), 1)  # Output "a" is sent at once.
        self.ws.push({"type": "response.done", "response": {"id": "r2", "status": "completed"}})
        await settle()
        self.assertEqual(self.ws.of("response.create"), [])  # Tool "b" is still running.
        gate.set()
        await settle()
        self.assertEqual(len(self.ws.of("conversation.item.create")), 2)
        self.assertEqual(len(self.ws.of("response.create")), 1)
        self.ws.push({"type": "response.created"})
        self.ws.push({"type": "response.function_call_arguments.done", "call_id": "c",
                      "response_id": "r3", "name": "press_key", "arguments": "{}"})
        self.ws.push({"type": "response.done", "response": {"id": "r3", "status": "completed"}})
        await settle()
        self.assertEqual(len(self.ws.of("response.create")), 2)  # Its response is done: reply at once.

    def _call_done(self, call_id, response_id):
        self.ws.push({"type": "response.function_call_arguments.done", "call_id": call_id,
                      "response_id": response_id, "name": "press_key", "arguments": "{}"})

    async def test_tool_calls_wait_for_a_finished_response_and_never_follow_a_cancelled_one(self):
        self._call_done("a", "resp_1")
        self._call_done("b", "resp_2")
        await settle()
        self.on_tool.assert_not_awaited()  # Nothing acts before its response completes.
        self.ws.push({"type": "response.done", "response": {"id": "resp_1", "status": "cancelled"}})
        self.ws.push({"type": "response.done", "response": {"id": "resp_2", "status": "completed"}})
        await settle()
        self.assertEqual(self.on_tool.await_count, 1)
        self.assertEqual([m["item"]["call_id"] for m in self.ws.of("conversation.item.create")], ["b"])

    async def test_speech_barge_in_before_response_done_voids_the_calls(self):
        self._call_done("a", "resp_1")
        await settle()
        self.ws.push({"type": "input_audio_buffer.speech_started"})  # The user cuts in first.
        self.ws.push({"type": "response.done", "response": {"id": "resp_1", "status": "completed"}})
        await settle()
        self.on_tool.assert_not_awaited()
        self.assertEqual(self.ws.of("conversation.item.create"), [])

    async def test_late_arguments_and_incomplete_responses_never_dispatch(self):
        self.ws.push({"type": "response.created", "response": {"id": "r1"}})
        self._call_done("a", "r1")
        self.ws.push({"type": "input_audio_buffer.speech_started"})
        self._call_done("late", "r1")  # Arguments for the interrupted response arrive afterwards.
        self.ws.push({"type": "response.done", "response": {"id": "r1", "status": "completed"}})
        self.ws.push({"type": "response.created", "response": {"id": "r2"}})
        self._call_done("b", "r2")
        self.ws.push({"type": "response.done", "response": {"id": "r2", "status": "incomplete"}})
        await settle()
        self.on_tool.assert_not_awaited()
        self.assertEqual(self.ws.of("conversation.item.create"), [])

    async def test_barge_in_cancels_a_running_call_and_close_cancels_it_too(self):
        gate, started = asyncio.Event(), []

        async def tool(name, args):
            started.append(name)
            await gate.wait()

        self.on_tool.side_effect = tool
        self._call_done("a", "r1")
        self.ws.push({"type": "response.done", "response": {"id": "r1", "status": "completed"}})
        await settle()
        self.assertEqual(started, ["press_key"])
        self.ws.push({"type": "input_audio_buffer.speech_started"})
        await settle()
        self.assertEqual(self.live._calls, {})
        gate.set()
        await settle()
        self.assertEqual(self.ws.of("conversation.item.create"), [])

    async def test_close_runs_on_close_callback_and_cancels_calls(self):
        gate, closed = asyncio.Event(), AsyncMock()
        live, _ = make_live(OPENAI, FakeWS(), on_close=closed, on_tool_call=lambda n, a: gate.wait())
        await live.start()
        live.ws.push({"type": "response.function_call_arguments.done", "call_id": "z",
                      "name": "click", "arguments": "{}"})
        live.ws.push({"type": "response.done", "response": {"id": None, "status": "completed"}})
        await settle()
        await live.close()
        closed.assert_awaited_once()
        self.assertEqual(live._calls, {})

    async def test_tool_failure_is_reported_to_the_model(self):
        self.on_tool.side_effect = ValueError("bad coordinates")
        self.ws.push({"type": "response.function_call_arguments.done", "call_id": "c2",
                      "name": "click", "arguments": "{}"})
        self.ws.push({"type": "response.done", "response": {"id": None, "status": "completed"}})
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

    async def test_server_error_event_is_not_fatal_but_hang_up_reports(self):
        self.ws.push({"type": "error", "error": {"message": "no active response"}})
        await settle()
        self.on_error.assert_not_awaited()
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

    async def test_duplex_needs_live_interactions_and_is_rejected_clearly(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "gem-key"}, clear=True):
            with self.assertRaises(RealtimeSTTError) as ctx:
                await LiveMultimodalSession(DUPLEX, on_partial=Mock(), connect=AsyncMock()).start()
        self.assertIn("Live Interactions", str(ctx.exception))
        self.assertTrue(is_live_multimodal_model("gemini:gemini-4-live"))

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
        self.ws.push({"setupComplete": {}})
        self.addAsyncCleanup(self.live.close)

    async def test_media_waits_for_setup_complete(self):
        live, _ = make_live(GEMINI, FakeWS())
        await live.start()
        sender = asyncio.create_task(live.send_audio(pcm(160), 16000, 1))
        await settle()
        self.assertFalse(sender.done())
        live.ws.push({"setupComplete": {}})
        await asyncio.wait_for(sender, 1)
        self.assertEqual(len(live.ws.of("realtimeInput")), 1)
        await live.close()

    async def test_setup_message(self):
        self.assertEqual(self.seen["uri"], (
            "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta."
            "GenerativeService.BidiGenerateContent?key=gem-key"))
        setup = self.ws.sent[0]["setup"]
        self.assertEqual(setup["model"], "models/gemini-live-1")
        self.assertIn("systemInstruction", setup)
        self.assertEqual(setup["generationConfig"]["responseModalities"], ["AUDIO"])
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

    async def test_interrupted_is_native_barge_in_and_keeps_the_transcript(self):
        self.ws.push({"serverContent": {"inputTranscription": {"text": "stop "}}})
        self.ws.push({"serverContent": {"interrupted": True}})
        self.ws.push({"serverContent": {"inputTranscription": {"text": "now"}}})
        self.ws.push({"serverContent": {"turnComplete": True}})
        await settle()
        self.on_barge_in.assert_awaited_once()
        self.assertEqual([c.args[0] for c in self.on_partial.await_args_list], ["stop ", "stop now"])
        self.on_final.assert_awaited_once_with("stop now")

    async def test_tool_call_cancellation_and_interruption_drop_calls(self):
        gate = asyncio.Event()

        async def tool(name, args):
            await gate.wait()

        self.on_tool.side_effect = tool
        self.ws.push({"toolCall": {"functionCalls": [{"id": "t1", "name": "press_key", "args": {}},
                                                       {"id": "t2", "name": "press_key", "args": {}}]}})
        await settle()
        self.ws.push({"toolCallCancellation": {"ids": ["t1"]}})
        await settle()
        self.assertEqual(set(self.live._calls), {"t2"})
        self.ws.push({"serverContent": {"interrupted": True}})
        await settle()
        self.assertEqual(self.live._calls, {})
        gate.set()
        await settle()
        self.assertEqual(self.ws.of("toolResponse"), [])

    async def test_transcript_is_final_as_soon_as_the_model_acts(self):
        self.ws.push({"serverContent": {"inputTranscription": {"text": "stop"}}})
        call = {"id": "x", "name": "steer", "args": {"text": "stop"}}
        self.ws.push({"toolCall": {"functionCalls": [call]}})
        await settle()
        self.on_final.assert_awaited_once_with("stop")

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

    async def test_realtime_mode_accepts_objective_or_goal(self):
        s = FakeDriveSession()
        await execute_live_tool(s, "realtime_mode", {"enabled": True, "objective": "beat level 2"})
        s.submit_hud.assert_awaited_once_with(text="beat level 2", hands_free=False)

    async def test_steer_prefers_live_steer_and_falls_back_to_planner(self):
        s = FakeDriveSession(busy=True)
        await execute_live_tool(s, "steer", {"text": "higher"})
        s.submit_hud.assert_awaited_once_with(text="higher", hands_free=False)
        s.pause.assert_awaited_once()  # Not a realtime run: replace the directive.
        s = FakeDriveSession(busy=True)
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
                     "response_id": "r", "name": "press_key", "arguments": json.dumps({"key": "enter"})})
            ws.push({"type": "response.done", "response": {"id": "r", "status": "completed"}})
            ws.push({"type": "conversation.item.input_audio_transcription.delta", "delta": "enter"})
            ws.push({"type": "conversation.item.input_audio_transcription.completed", "transcript": "enter"})
            await settle()
            session.command.assert_awaited_once_with("press", {"key": "enter"})
            session.set_caption.assert_any_await("enter")
            judge.assert_not_awaited()
            session.submit_hud.assert_not_awaited()
            await bridge.close()
        self.assertTrue(ws.closed)

    async def test_stream_eof_publishes_idle_error_and_reconnects_when_not_busy(self):
        ws = FakeWS()
        session = FakeDriveSession(model="openai:gpt-realtime-2.1")
        bridge = SessionAudioBridge(session)

        async def connect(uri, **kwargs):
            return ws

        meta = SimpleNamespace(sample_rate=24000, channels=1, final=False, cancel=False)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk"}, clear=True), \
                patch("partyline.desktop_drive_live_session.websockets.connect", connect):
            await bridge.handle_chunk(meta, pcm())
            for _ in range(50):
                if ws.of("input_audio_buffer.append"):
                    break
                await asyncio.sleep(0)
            await ws.close()  # Provider EOF.
            await settle()
            session.hud.assert_awaited_once_with("idle", "Live session closed.", caption="")
            self.assertIsNone(bridge.stream)
            await bridge.close()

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
        idle.hud.assert_not_awaited()  # Never flip the helper into "listening" mid-session.


class RealSessionToolTests(unittest.IsolatedAsyncioTestCase):
    """Live tools against a real DriveSession, so dispatch and pause semantics are not mocked."""

    async def asyncSetUp(self):
        self.hub = Mock()
        self.hub.runtime.db.get_setting.return_value = None
        self.sent, self.stall, self.reject = [], False, set()

        async def send_json(msg):
            self.sent.append(msg)
            if msg["type"] == "drive_cmd" and not self.stall:
                self.session.ack(Ack(**msg, ok=msg["verb"] not in self.reject))

        device = {"socket": SimpleNamespace(send_json=send_json), "owner_id": 1}
        self.session = DriveSession(self.hub, device, Owner(owner_label="Me", device_id="d", user_id=1), None)
        self.session.frame(*decode_binary(frame(self.session.id)))

    def cmds(self):
        return [m for m in self.sent if m["type"] == "drive_cmd"]

    async def test_motor_tool_runs_with_no_active_directive(self):
        self.assertIsNone(self.session.task)
        self.assertEqual(await execute_live_tool(self.session, "press_key", {"key": "enter"}), {"ok": True})
        self.assertEqual([c["verb"] for c in self.cmds()], ["press"])
        self.assertFalse(self.session.busy)

    async def test_motor_tool_moves_helper_to_driving_first(self):
        statuses = []
        real_hud = self.session.hud

        async def hud(status, text, *a, **kw):
            statuses.append((status, len(self.cmds())))
            await real_hud(status, text, *a, **kw)

        self.session.hud = hud
        await self.session.hud("listening", "Listening")
        await execute_live_tool(self.session, "press_key", {"key": "enter"})
        self.assertIn(("driving", 0), statuses)  # Before the first command is sent.

    async def test_voice_stop_drops_queued_tool_calls(self):
        self.stall = True
        first = asyncio.create_task(execute_live_tool(self.session, "press_key", {"key": "a"}))
        queued = asyncio.create_task(execute_live_tool(self.session, "press_key", {"key": "b"}))
        await settle()
        await stop_driving(self.session)
        self.stall = False
        self.assertFalse((await asyncio.wait_for(first, 1))["ok"])
        self.assertEqual(await asyncio.wait_for(queued, 1), {"ok": False, "error": "stopped by user"})
        self.assertEqual([c["args"]["key"] for c in self.cmds()], ["a"])

    async def test_second_cancel_cannot_skip_the_helper_stop(self):
        await self.session.hud("listening", "Listening")
        gate, sent = asyncio.Event(), []
        real_hud = self.session.hud

        async def slow_hud(status, text, *a, **kw):
            if status == "idle":
                await gate.wait()  # The idle send blocks, like a slow helper socket.
            sent.append(status)
            await real_hud(status, text, *a, **kw)

        self.session.hud = slow_hud
        self.stall = True
        call = asyncio.create_task(execute_live_tool(self.session, "press_key", {"key": "w"}))
        await settle()
        call.cancel()
        await settle()
        call.cancel()  # Barge-in cleanup is cancelled again by close.
        with self.assertRaises(asyncio.CancelledError):
            await call
        closing = asyncio.create_task(release_live(self.session))
        await settle()
        gate.set()
        await asyncio.wait_for(closing, 1)
        self.assertEqual(sent[-1], "idle")  # The stop still reached the helper.

    async def test_close_cancels_every_queued_call_before_cleanup(self):
        live = LiveMultimodalSession(
            OPENAI, on_partial=Mock(), connect=AsyncMock(return_value=FakeWS()),
            on_tool_call=lambda n, a: execute_live_tool(self.session, n, a),
            on_close=lambda: release_live(self.session))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk"}, clear=True):
            await live.start()
        self.stall = True
        for call_id, key in (("a", "a"), ("b", "b")):
            live._spawn_tool(call_id, "press_key", {"key": key})
        await settle()
        self.stall = False
        await live.close()
        await settle()
        self.assertEqual([c["args"]["key"] for c in self.cmds()], ["a"])  # "b" never reaches the helper.

    async def test_replacement_releases_dropped_stream_keys_before_its_first_command(self):
        old = open_live(self.session)
        await execute_live_tool(self.session, "hold_key", {"key": "shift"}, old)
        new = open_live(self.session)  # Reconnect: the old stream is dead.
        await execute_live_tool(self.session, "press_key", {"key": "b"}, new)
        self.assertEqual([c["verb"] for c in self.cmds()], ["hold", "release", "press"])
        self.assertEqual(self.session.held, set())
        await release_live(self.session, old)  # Delayed old close finds nothing left to do.
        self.assertEqual(len(self.cmds()), 3)

    async def test_same_key_is_released_then_reheld_and_delayed_old_close_leaves_it_alone(self):
        old = open_live(self.session)
        await execute_live_tool(self.session, "hold_key", {"key": "shift"}, old)
        new = open_live(self.session)
        await execute_live_tool(self.session, "hold_key", {"key": "shift"}, new)
        self.assertEqual([c["verb"] for c in self.cmds()], ["hold", "release", "hold"])
        await release_live(self.session, old)
        self.assertEqual(self.session.held, {"shift"})  # The replacement's hold survives.
        await release_live(self.session, new)
        self.assertEqual(self.session.held, set())

    async def test_rejected_stale_release_blocks_the_replacements_command(self):
        old = open_live(self.session)
        await execute_live_tool(self.session, "hold_key", {"key": "shift"}, old)
        self.reject = {"release"}
        new = open_live(self.session)
        out = await execute_live_tool(self.session, "press_key", {"key": "b"}, new)
        self.assertFalse(out["ok"])
        self.hub.drop.assert_called_once_with(self.session)
        self.assertNotIn("press", [c["verb"] for c in self.cmds()])  # Never dispatched over a stuck key.

    async def test_shutdown_latches_so_a_retry_cannot_slip_a_command_past_a_pending_drop(self):
        old = open_live(self.session)
        await execute_live_tool(self.session, "hold_key", {"key": "shift"}, old)
        self.reject = {"release"}
        new = open_live(self.session)
        await execute_live_tool(self.session, "press_key", {"key": "b"}, new)  # Release rejected: drop.
        self.reject = set()  # The helper would now accept a retry, but shutdown is already scheduled.
        out = await execute_live_tool(self.session, "press_key", {"key": "c"}, new)
        self.assertFalse(out["ok"])
        self.assertEqual(self.hub.drop.call_count, 1)
        self.assertEqual([c["verb"] for c in self.cmds()], ["hold", "release"])

    async def test_latched_shutdown_blocks_handoff_and_steer_entry_points_too(self):
        old = open_live(self.session)
        await execute_live_tool(self.session, "hold_key", {"key": "shift"}, old)
        self.reject = {"release"}
        new = open_live(self.session)
        await execute_live_tool(self.session, "press_key", {"key": "b"}, new)
        self.reject = set()
        self.session.submit_hud = AsyncMock()
        before = len(self.cmds())
        for name, args in (("realtime_mode", {"enabled": True, "goal": "enter"}),
                           ("realtime_mode", {"enabled": False}), ("steer", {"text": "enter"})):
            self.assertFalse((await execute_live_tool(self.session, name, args, new))["ok"])
        self.session.submit_hud.assert_not_awaited()
        self.assertEqual(len(self.cmds()), before)  # No retry release, no press.

    async def test_a_rejected_release_fails_closed(self):
        self.reject = {"release"}
        owner = open_live(self.session)
        await execute_live_tool(self.session, "hold_key", {"key": "shift"}, owner)
        await release_live(self.session, owner)
        self.hub.drop.assert_called_once_with(self.session)

    async def test_delayed_old_cleanup_never_recreates_a_stop_over_the_replacement(self):
        old = open_live(self.session)
        self.stall = True
        first = asyncio.create_task(execute_live_tool(self.session, "press_key", {"key": "a"}, old))
        await settle()
        first.cancel()  # Barge-in aborts the old press and idles the helper once.
        with self.assertRaises(asyncio.CancelledError):
            await first
        new = open_live(self.session)
        second = asyncio.create_task(execute_live_tool(self.session, "press_key", {"key": "b"}, new))
        await settle()
        self.assertEqual(self.session.status, "driving")
        await release_live(self.session, old)  # The old socket finally closes.
        self.assertEqual(self.session.status, "driving")
        self.assertFalse(second.done())
        second.cancel()
        await release_live(self.session, new)

    async def test_closing_a_pending_hold_releases_the_key_so_new_directives_are_accepted(self):
        owner = {}
        self.stall = True
        call = asyncio.create_task(execute_live_tool(self.session, "hold_key", {"key": "shift"}, owner))
        await settle()
        self.assertEqual(self.session.held, {"shift"})  # Recorded before any ACK.
        call.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await call
        self.stall = False
        await release_live(self.session, owner)
        self.assertEqual(self.session.held, set())
        self.assertEqual(self.cmds()[-1]["verb"], "release")

    async def test_live_hold_is_refused_during_a_planner_run_and_never_releases_its_keys(self):
        self.session.task = planner = asyncio.create_task(asyncio.Event().wait())
        self.session.held.add("shift")  # The planner's own key.
        out = await execute_live_tool(self.session, "hold_key", {"key": "ctrl"})
        self.assertFalse(out["ok"])
        await release_live(self.session)
        self.assertEqual(self.cmds(), [])  # Nothing was sent, no release for the planner's Shift.
        self.assertEqual(self.session.held, {"shift"})
        planner.cancel()

    async def test_closing_an_old_stream_never_cancels_its_replacements_command(self):
        old = open_live(self.session)
        await execute_live_tool(self.session, "press_key", {"key": "a"}, old)
        new = open_live(self.session)
        self.stall = True
        call = asyncio.create_task(execute_live_tool(self.session, "press_key", {"key": "b"}, new))
        await settle()
        await release_live(self.session, old)  # Old stream's delayed cleanup.
        self.assertFalse(call.done())
        self.assertEqual(self.session.status, "driving")
        self.stall = False
        call.cancel()
        await release_live(self.session, new)

    async def test_tool_call_inside_a_planner_run_is_abortable(self):
        self.session.task = planner = asyncio.create_task(asyncio.Event().wait())
        self.assertTrue(self.session.busy)
        self.stall = True
        call = asyncio.create_task(execute_live_tool(self.session, "press_key", {"key": "w"}))
        await settle()
        call.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await call
        self.assertEqual(self.session.status, "idle")
        planner.cancel()

    async def test_stream_close_aborts_command_and_releases_held_keys(self):
        await execute_live_tool(self.session, "hold_key", {"key": "shift"})
        self.stall = True
        call = asyncio.create_task(execute_live_tool(self.session, "press_key", {"key": "w"}))
        await settle()
        call.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await call
        self.assertEqual(self.session.status, "idle")  # The helper is told to stop acting.
        self.stall = False
        await release_live(self.session)
        self.assertFalse(self.session.busy)
        self.assertEqual(self.session.held, set())

    async def test_pausing_a_running_tool_reports_back_and_the_next_tool_still_works(self):
        self.stall = True
        call = asyncio.create_task(execute_live_tool(self.session, "press_key", {"key": "enter"}))
        await settle()
        self.assertTrue(self.session.busy)  # A running motor command is an interruptible directive.
        await self.session.pause()
        self.assertEqual(await asyncio.wait_for(call, 1), {"ok": False, "error": "paused by user"})
        self.stall = False
        self.assertEqual(await execute_live_tool(self.session, "press_key", {"key": "enter"}), {"ok": True})

    async def test_parallel_motor_calls_run_in_order(self):
        calls = [asyncio.create_task(execute_live_tool(self.session, "press_key", {"key": k}))
                 for k in ("a", "b", "c")]
        self.assertEqual([r["ok"] for r in await asyncio.wait_for(asyncio.gather(*calls), 1)], [True] * 3)
        self.assertEqual([c["args"]["key"] for c in self.cmds()], ["a", "b", "c"])

    async def _start_slow_plan(self):
        started = asyncio.Event()

        async def slow_plan(*args):
            started.set()
            await asyncio.Event().wait()
            yield 'done "never"\n'

        patcher = patch("partyline.desktop_drive_loop.stream_plan", slow_plan)
        patcher.start()
        self.addCleanup(patcher.stop)
        first = self.session.task, asyncio.create_task(self.session.run(text="drive"))
        await asyncio.wait_for(started.wait(), 1)
        return first[1]

    async def test_steer_during_realtime_run_keeps_the_motor_loop_running(self):
        run = await self._start_slow_plan()
        task = self.session.task
        self.session.realtime_active, self.session.steer = True, AsyncMock()
        await execute_live_tool(self.session, "steer", {"text": "left"})
        self.session.steer.assert_awaited_once_with("left")
        self.assertTrue(self.session.busy)
        self.assertIs(self.session.task, task)
        self.session.interrupt("aborted", "done")
        await run

    async def test_steer_without_realtime_run_pauses_then_replans(self):
        run = await self._start_slow_plan()
        first = self.session.task
        await execute_live_tool(self.session, "steer", {"text": "left"})
        self.assertTrue(first.done())
        self.assertTrue((await run).paused_by_user)
        self.assertIsNot(self.session.task, first)  # A fresh planner turn replaced it.
        self.session.interrupt("aborted", "done")
        await asyncio.gather(self.session.task, return_exceptions=True)

    async def test_set_keys_is_owned_by_the_stream_and_released_when_it_closes(self):
        owner = open_live(self.session)
        self.assertEqual(await execute_live_tool(self.session, "set_keys", {"keys": ["w", "shift"]}, owner),
                         {"ok": True})
        self.assertEqual(self.session.held, {"w", "shift"})
        await execute_live_tool(self.session, "set_keys", {"keys": ["w"]}, owner)
        self.assertEqual(self.session.held, {"w"})
        self.assertEqual(set(self.session.__dict__["_live_keys"]), {"w"})  # Released keys leave the ledger.
        await release_live(self.session, owner)
        self.assertEqual(self.session.held, set())
        self.assertFalse(self.session.__dict__["_live_keys"])

    async def test_set_keys_keys_are_released_by_the_replacement_stream(self):
        old = open_live(self.session)
        await execute_live_tool(self.session, "set_keys", {"keys": ["w"]}, old)
        new = open_live(self.session)  # Reconnect without a clean close.
        await execute_live_tool(self.session, "press_key", {"key": "b"}, new)
        self.assertEqual(self.session.held, set())

    async def test_set_keys_never_touches_a_running_planner_runs_keys(self):
        self.session.task = planner = asyncio.create_task(asyncio.Event().wait())
        await self.session.command("hold", {"key": "a"})
        before = len(self.cmds())
        for name, args in (("set_keys", {"keys": ["w"]}), ("hold_key", {"key": "w"}),
                           ("release_key", {"key": "a"})):
            out = await execute_live_tool(self.session, name, args)
            self.assertFalse(out["ok"], name)
        self.assertEqual(len(self.cmds()), before)
        self.assertEqual(self.session.held, {"a"})
        self.assertFalse(self.session.__dict__.get("_live_keys"))
        await self.session.release_keys()
        planner.cancel()

    async def test_planner_starting_during_the_hud_send_still_blocks_set_keys(self):
        gate, real_hud = asyncio.Event(), self.session.hud

        async def slow_hud(*a, **kw):
            await gate.wait()
            await real_hud(*a, **kw)

        self.session.hud = slow_hud
        call = asyncio.create_task(execute_live_tool(self.session, "set_keys", {"keys": ["w"]}))
        await settle()
        self.session.task = planner = asyncio.create_task(asyncio.Event().wait())
        await self.session.command("hold", {"key": "a"})  # The planner's own key.
        gate.set()
        out = await asyncio.wait_for(call, 1)
        self.assertFalse(out["ok"])
        self.assertEqual(self.session.held, {"a"})
        self.assertNotIn("set_keys", [c["verb"] for c in self.cmds()])
        await self.session.release_keys()
        planner.cancel()

    def test_game_tick_is_not_a_live_tool_but_is_tracked_like_set_keys(self):
        from partyline.desktop_drive_live_tools import claim_keys, settle_keys
        with self.assertRaises(ValueError):
            validate_tool_call("game_tick", {"keys": ["w"], "dx": 1}, 100, 100)
        ledger = self.session.__dict__.setdefault("_live_keys", {"z": 1})
        claim_keys(self.session, 7, "game_tick", {"keys": ["w"], "dx": 1})
        self.assertEqual(ledger, {"z": 1, "w": 7})
        settle_keys(self.session, "game_tick", {"keys": ["w"]})
        self.assertEqual(ledger, {"w": 7})

    async def test_stop_after_hold_key_releases_the_key(self):
        await execute_live_tool(self.session, "hold_key", {"key": "shift"})
        self.assertEqual(self.session.held, {"shift"})
        bridge = self.session.audio_stream
        bridge._hf_gen = 1
        judge = AsyncMock(return_value=True)
        with patch("partyline.desktop_drive_audio_stream.evaluate_addressed", judge):
            await bridge._process_hands_free_item(1, "stop", None)
        judge.assert_not_awaited()
        self.assertEqual(self.session.held, set())
        self.assertEqual([c["verb"] for c in self.cmds()], ["hold", "release"])
        self.assertEqual(self.session.text, "Stopped")
