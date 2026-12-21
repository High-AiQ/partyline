"""Focused tests for live Realtime WS transcription and is_for_me hands-free gating."""

import asyncio
import base64
import json
import os
import socket
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import websockets

from partyline.desktop_drive_audio_stream import create_realtime_stream
from partyline.desktop_drive_decisions import (
    GEMINI_DECISIONS_URL,
    OPENAI_DECISIONS_URL,
    evaluate_addressed,
)
from partyline.desktop_drive_events import Owner
from partyline.desktop_drive_local_realtime import (
    LocalRealtimeSupervisor,
    loopback_target,
    port_ready,
    resolve_launcher,
)
from partyline.desktop_drive_protocol import Ack, decode_binary
from partyline.desktop_drive_realtime_stt import (
    AdaptiveEndpoint,
    RealtimeSTTError,
    RealtimeTranscriptionStream,
    pcm16_rms,
    realtime_ws_url,
    resample_pcm16,
)
from partyline.desktop_drive_session import DriveSession
from partyline.desktop_drive_settings import (
    LOCAL_NEMOTRON_MODEL,
    LOCAL_VOXTRAL_MODEL,
    DriveSettings,
)
from tests.test_desktop_drive_engine import frame, packet


def _tone_pcm16(samples: int, amplitude: int = 8000) -> bytes:
    return struct.pack(f"<{samples}h", *((amplitude if i % 2 == 0 else -amplitude) for i in range(samples)))


def _silence_pcm16(samples: int) -> bytes:
    return b"\x00\x00" * samples


class ResampleAndUrlTests(unittest.TestCase):
    def test_realtime_ws_url_normalization_and_validation(self):
        self.assertEqual(realtime_ws_url("http://127.0.0.1:8123"), "ws://127.0.0.1:8123/v1/realtime")
        self.assertEqual(realtime_ws_url("https://asr.example.test/v1"), "wss://asr.example.test/v1/realtime")
        self.assertEqual(realtime_ws_url("ws://127.0.0.1:8123/v1/realtime"), "ws://127.0.0.1:8123/v1/realtime")
        for bad in ("ftp://127.0.0.1:8123", "http://user:pass@127.0.0.1:8123", "not-a-url"):
            with self.assertRaises(RealtimeSTTError):
                realtime_ws_url(bad)

    def test_pure_python_resample_16k_to_24k_and_stereo_downmix(self):
        pcm_16k = _tone_pcm16(160, 4000)
        out_24k, tail = resample_pcm16(pcm_16k, 16000, 24000, channels=1)
        self.assertEqual(len(out_24k), 240 * 2)
        self.assertEqual(tail, -4000)
        # Second chunk continues smoothly with tail state.
        out_next, _ = resample_pcm16(pcm_16k, 16000, 24000, channels=1, tail=tail)
        self.assertEqual(len(out_next), 240 * 2)

        # Stereo -> mono average.
        stereo = struct.pack("<4h", 1000, 3000, -2000, -4000)
        mono, _ = resample_pcm16(stereo, 16000, 16000, channels=2)
        self.assertEqual(struct.unpack("<2h", mono), (2000, -3000))
        self.assertGreater(pcm16_rms(pcm_16k), 3000.0)
        self.assertEqual(pcm16_rms(_silence_pcm16(160)), 0.0)


class MockRealtimeServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_openai_realtime_protocol_resamples_and_streams_captions(self):
        received = []
        headers_seen = {}

        async def handler(ws):
            headers_seen.update({k.lower(): v for k, v in ws.request.headers.items()})
            async for raw in ws:
                msg = json.loads(raw)
                received.append(msg)
                if msg["type"] == "input_audio_buffer.append":
                    await ws.send(json.dumps({
                        "type": "conversation.item.input_audio_transcription.delta",
                        "delta": "scroll ",
                    }))
                    await ws.send(json.dumps({
                        "type": "conversation.item.input_audio_transcription.delta",
                        "delta": "down",
                    }))
                    await ws.send(json.dumps({
                        "type": "conversation.item.input_audio_transcription.completed",
                        "transcript": "scroll down",
                    }))

        partials = []
        finals = []
        done = asyncio.Event()

        async def on_partial(text):
            partials.append(text)

        async def on_final(text):
            finals.append(text)
            done.set()

        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            settings = DriveSettings(realtime_stt_model="openai:gpt-4o-transcribe")
            with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test-openai-secret"}, clear=True):
                stream = RealtimeTranscriptionStream(
                    settings,
                    on_partial=on_partial,
                    on_final=on_final,
                    openai_url=f"ws://127.0.0.1:{port}/v1/realtime?intent=transcription",
                )
                await stream.start()
                await stream.send_audio(_tone_pcm16(160), 16000, 1)
                await asyncio.wait_for(done.wait(), 3)
                await stream.cancel()
                await stream.close()

        self.assertEqual(headers_seen.get("authorization"), "Bearer sk-test-openai-secret")
        self.assertNotIn("openai-beta", headers_seen)
        self.assertEqual(received[0]["type"], "session.update")
        session_cfg = received[0]["session"]
        self.assertEqual(session_cfg["type"], "transcription")
        audio_in = session_cfg["audio"]["input"]
        self.assertEqual(audio_in["format"], {"type": "audio/pcm", "rate": 24000})
        self.assertEqual(audio_in["transcription"], {"model": "gpt-4o-transcribe"})
        self.assertEqual(audio_in["turn_detection"],
                         {"type": "server_vad", "silence_duration_ms": 450})
        appended = base64.b64decode(received[1]["audio"])
        self.assertEqual(len(appended), 240 * 2)  # 16 kHz -> 24 kHz
        self.assertEqual(received[2]["type"], "input_audio_buffer.clear")
        self.assertIn("scroll", partials)
        self.assertIn("scroll down", partials)
        self.assertEqual(finals, ["scroll down"])

    async def test_local_voxtral_realtime_protocol_never_leaks_keys_and_commits_on_silence(self):
        received = []
        headers_seen = {}
        path_seen = None
        protocol_errors = []

        async def handler(ws):
            nonlocal path_seen
            path_seen = ws.request.path
            headers_seen.update({k.lower(): v for k, v in ws.request.headers.items()})
            await ws.send(json.dumps({"type": "session.created", "id": "sess-vox-1"}))
            gen_open = False
            utterance = 0
            appends_in_utt = 0
            async for raw in ws:
                msg = json.loads(raw)
                received.append(msg)
                kind = msg["type"]
                if kind == "input_audio_buffer.commit":
                    if msg.get("final") is True:
                        if not gen_open:
                            protocol_errors.append("final commit without open generation")
                        gen_open = False
                        text = "press enter" if utterance == 1 else "scroll down"
                        await ws.send(json.dumps({"type": "transcription.delta", "delta": text.split()[1]}))
                        await ws.send(json.dumps({"type": "transcription.done", "text": text}))
                    else:
                        gen_open = True
                        utterance += 1
                        appends_in_utt = 0
                elif kind == "input_audio_buffer.append":
                    if not gen_open:
                        protocol_errors.append("audio appended before initial commit")
                        continue
                    appends_in_utt += 1
                    if appends_in_utt == 1:
                        word = "press " if utterance == 1 else "scroll "
                        await ws.send(json.dumps({"type": "transcription.delta", "delta": word}))

        partials = []
        finals = []
        done = asyncio.Event()

        async def on_partial(text):
            partials.append(text)

        async def on_final(text):
            finals.append(text)
            if len(finals) >= 2:
                done.set()

        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            settings = DriveSettings(
                realtime_stt_model=LOCAL_VOXTRAL_MODEL,
                realtime_stt_base_url=f"http://127.0.0.1:{port}",
            )
            with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-never-send-this"}, clear=True):
                stream = RealtimeTranscriptionStream(
                    settings,
                    on_partial=on_partial,
                    on_final=on_final,
                    silence_duration_s=0.05,
                )
                await stream.start()
                raw_speech = _tone_pcm16(800, 6000)
                await stream.send_audio(raw_speech, 16000, 1)
                await stream.send_audio(_silence_pcm16(1000), 16000, 1)
                for _ in range(30):
                    if len(finals) >= 1:
                        break
                    await asyncio.sleep(0.02)
                # Utterance 2 must re-open generation with non-final commit, then finalize (final=True).
                await stream.send_audio(raw_speech, 16000, 1)
                await stream.send_audio(_silence_pcm16(1000), 16000, 1)
                await asyncio.wait_for(done.wait(), 3)
                await stream.close()

        self.assertEqual(protocol_errors, [])
        self.assertEqual(path_seen, "/v1/realtime")
        self.assertNotIn("authorization", headers_seen)
        self.assertNotIn("openai-beta", headers_seen)
        self.assertEqual(received[0], {
            "type": "session.update",
            "model": "mistralai/Voxtral-Mini-4B-Realtime-2602",
        })
        self.assertEqual(received[1], {"type": "input_audio_buffer.commit"})
        appended = base64.b64decode(received[2]["audio"])
        self.assertEqual(appended, raw_speech)  # native 16 kHz PCM16
        self.assertTrue(any(m == {"type": "input_audio_buffer.commit", "final": True} for m in received))
        self.assertIn("press", partials)
        self.assertEqual(finals, ["press enter", "scroll down"])

    async def test_vllm_continuous_pcm_while_finishing_does_not_lose_next_utterance(self):
        # Reproduces native 100 ms continuous PCM arriving between final:true and transcription.done.
        release_done_1 = asyncio.Event()
        got_final_1 = asyncio.Event()
        commits_while_finishing = []
        finals = []
        done_2 = asyncio.Event()

        async def handler(ws):
            await ws.send(json.dumps({"type": "session.created", "id": "sess-cont"}))
            gen_open = False
            finishing = False
            utterance = 0
            async for raw in ws:
                msg = json.loads(raw)
                kind = msg["type"]
                if kind == "input_audio_buffer.commit":
                    if msg.get("final") is True:
                        gen_open = False
                        if utterance == 1:
                            finishing = True
                            got_final_1.set()

                            async def finish_1():
                                nonlocal finishing
                                await release_done_1.wait()
                                finishing = False
                                await ws.send(json.dumps({
                                    "type": "transcription.done", "text": "first command",
                                }))

                            asyncio.create_task(finish_1())
                        else:
                            await ws.send(json.dumps({
                                "type": "transcription.done", "text": "second command",
                            }))
                    else:
                        if finishing:
                            commits_while_finishing.append(msg)
                            continue  # vLLM ignores non-final commit while previous generation finishes
                        gen_open = True
                        utterance += 1
                elif kind == "input_audio_buffer.append":
                    if gen_open and utterance == 2:
                        await ws.send(json.dumps({"type": "transcription.delta", "delta": "second"}))

        async def on_final(text):
            finals.append(text)
            if len(finals) >= 2:
                done_2.set()

        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            settings = DriveSettings(
                realtime_stt_model=LOCAL_VOXTRAL_MODEL,
                realtime_stt_base_url=f"http://127.0.0.1:{port}",
            )
            stream = RealtimeTranscriptionStream(
                settings, on_partial=lambda _t: asyncio.sleep(0),
                on_final=on_final, silence_duration_s=0.05,
            )
            await stream.start()
            # Utterance 1 triggers final:true commit, but server hasn't sent transcription.done yet.
            await stream.send_audio(_tone_pcm16(800, 6000), 16000, 1)
            await stream.send_audio(_silence_pcm16(1000), 16000, 1)
            await asyncio.wait_for(got_final_1.wait(), 2)
            # Continuous native PCM packets arrive BEFORE transcription.done (silence + utterance 2).
            await stream.send_audio(_silence_pcm16(800), 16000, 1)
            await stream.send_audio(_tone_pcm16(800, 6000), 16000, 1)
            release_done_1.set()
            await asyncio.sleep(0.05)
            await stream.send_audio(_silence_pcm16(1000), 16000, 1)
            await asyncio.wait_for(done_2.wait(), 3)
            await stream.close()

        self.assertEqual(commits_while_finishing, [])
        self.assertEqual(finals, ["first command", "second command"])

    async def test_unreachable_realtime_server_reports_safe_error(self):
        settings = DriveSettings(
            realtime_stt_model=LOCAL_VOXTRAL_MODEL,
            realtime_stt_base_url="http://127.0.0.1:1",
        )
        stream = RealtimeTranscriptionStream(
            settings, on_partial=lambda _t: asyncio.sleep(0), on_final=lambda _t: asyncio.sleep(0),
            handshake_timeout=1.0,
        )
        with self.assertRaises(RealtimeSTTError) as ctx:
            await stream.start()
        self.assertIn("Could not connect to the live transcription server", str(ctx.exception))
        self.assertTrue(stream.closed)

    async def test_noisy_audio_with_transcript_deltas_commits_after_transcript_idle(self):
        commits = []
        finals = []
        partial_ready = asyncio.Event()
        done = asyncio.Event()

        async def handler(ws):
            await ws.send(json.dumps({"type": "session.created", "id": "sess-noisy"}))
            appends = 0
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "input_audio_buffer.append":
                    appends += 1
                    if appends == 1:
                        await ws.send(json.dumps({"type": "transcription.delta", "delta": "open "}))
                    elif appends == 2:
                        await ws.send(json.dumps({"type": "transcription.delta", "delta": "settings"}))
                elif msg["type"] == "input_audio_buffer.commit" and msg.get("final") is True:
                    commits.append(msg)
                    await ws.send(json.dumps({"type": "transcription.done", "text": "open settings"}))

        async def on_partial(text):
            if text == "open settings":
                partial_ready.set()

        async def on_final(text):
            finals.append(text)
            done.set()

        clock = _FakeTimerClock()
        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            settings = DriveSettings(
                realtime_stt_model=LOCAL_NEMOTRON_MODEL,
                realtime_stt_base_url=f"http://127.0.0.1:{port}",
            )
            stream = RealtimeTranscriptionStream(
                settings, on_partial=on_partial, on_final=on_final,
                silence_duration_s=0.55, transcript_idle_s=1.0, call_later=clock.call_later,
            )
            await stream.start()
            noisy_chunk = _tone_pcm16(1280, 600)  # 80 ms at 600 RMS (>300 RMS)
            self.assertGreaterEqual(pcm16_rms(noisy_chunk), 500.0)
            await stream.send_audio(noisy_chunk, 16000, 1)
            await stream.send_audio(noisy_chunk, 16000, 1)
            await asyncio.wait_for(partial_ready.wait(), 2.0)
            # Keep streaming noisy >=500 RMS frames; transcript_idle_s commits after 1.0 s of no new words.
            clock.advance(0.50)
            await stream.send_audio(noisy_chunk, 16000, 1)
            self.assertEqual(commits, [])
            clock.advance(0.50)
            await asyncio.wait_for(done.wait(), 2.0)
            await stream.close()

        self.assertEqual(len(commits), 1)
        self.assertEqual(finals, ["open settings"])

    async def test_steady_ambient_noise_adapts_floor_and_commits_after_speech(self):
        commits = []
        finals = []
        ambient_seen = asyncio.Event()
        done = asyncio.Event()

        async def handler(ws):
            await ws.send(json.dumps({"type": "session.created", "id": "sess-amb"}))
            appends = 0
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "input_audio_buffer.append":
                    appends += 1
                    if appends == 5:
                        ambient_seen.set()
                elif msg["type"] == "input_audio_buffer.commit" and msg.get("final") is True:
                    commits.append(msg)
                    await ws.send(json.dumps({"type": "transcription.done", "text": "scroll down"}))

        async def noop(_text):
            return None

        async def on_final(text):
            finals.append(text)
            done.set()

        clock = _FakeTimerClock()
        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            settings = DriveSettings(
                realtime_stt_model=LOCAL_NEMOTRON_MODEL,
                realtime_stt_base_url=f"http://127.0.0.1:{port}",
            )
            stream = RealtimeTranscriptionStream(
                settings, on_partial=noop, on_final=on_final,
                silence_duration_s=0.55, transcript_idle_s=1.0, call_later=clock.call_later,
            )
            await stream.start()
            ambient = _tone_pcm16(1280, 600)   # 80 ms at 600 RMS (above flat 300 RMS)
            speech = _tone_pcm16(1280, 2500)   # 80 ms at 2500 RMS
            # 1. 400 ms steady ambient noise seeds floor ~600 RMS without a spurious commit.
            for _ in range(5):
                await stream.send_audio(ambient, 16000, 1)
            await asyncio.wait_for(ambient_seen.wait(), 2.0)
            self.assertEqual(commits, [])
            self.assertGreaterEqual(stream.vad.floor, 500.0)
            # 2. 2.0 s of louder speech without partials preserves has_speech and floor.
            for _ in range(25):
                await stream.send_audio(speech, 16000, 1)
            self.assertTrue(stream.vad.has_speech)
            self.assertLess(stream.vad.floor, 800.0)
            self.assertEqual(commits, [])
            # 3. 560 ms return to 600 RMS ambient noise commits promptly after 0.55 s.
            for _ in range(7):
                await stream.send_audio(ambient, 16000, 1)
            await asyncio.wait_for(done.wait(), 2.0)
            await stream.close()

        self.assertEqual(len(commits), 1)
        self.assertEqual(finals, ["scroll down"])

    async def test_initial_speech_without_partials_commits_on_silence(self):
        commits = []
        finals = []
        done = asyncio.Event()

        async def handler(ws):
            await ws.send(json.dumps({"type": "session.created", "id": "sess-init"}))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "input_audio_buffer.commit" and msg.get("final") is True:
                    commits.append(msg)
                    await ws.send(json.dumps({"type": "transcription.done", "text": "press enter"}))

        async def noop(_text):
            return None

        async def on_final(text):
            finals.append(text)
            done.set()

        clock = _FakeTimerClock()
        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            settings = DriveSettings(
                realtime_stt_model=LOCAL_NEMOTRON_MODEL,
                realtime_stt_base_url=f"http://127.0.0.1:{port}",
            )
            stream = RealtimeTranscriptionStream(
                settings, on_partial=noop, on_final=on_final,
                silence_duration_s=0.55, transcript_idle_s=1.0, call_later=clock.call_later,
            )
            await stream.start()
            # 240 ms at 1200 RMS then 560 ms at 0 RMS (80 ms frames, no partials) must commit at 0.55 s.
            for _ in range(3):
                await stream.send_audio(_tone_pcm16(1280, 1200), 16000, 1)
            for _ in range(7):
                await stream.send_audio(_silence_pcm16(1280), 16000, 1)
            await asyncio.wait_for(done.wait(), 2.0)
            await stream.close()

        self.assertEqual(len(commits), 1)
        self.assertEqual(finals, ["press enter"])

    async def test_repeated_transcript_deltas_reset_idle_timer_mid_sentence(self):
        commits = []
        finals = []
        partial_seen = asyncio.Event()
        done = asyncio.Event()
        words = ["please ", "open ", "the ", "terminal"]

        async def handler(ws):
            await ws.send(json.dumps({"type": "session.created", "id": "sess-multi"}))
            appends = 0
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "input_audio_buffer.append":
                    if appends < len(words):
                        await ws.send(json.dumps({"type": "transcription.delta", "delta": words[appends]}))
                    appends += 1
                elif msg["type"] == "input_audio_buffer.commit" and msg.get("final") is True:
                    commits.append(msg)
                    await ws.send(json.dumps({
                        "type": "transcription.done", "text": "".join(words),
                    }))

        async def on_partial(text):
            if text:
                partial_seen.set()

        async def on_final(text):
            finals.append(text)
            done.set()

        clock = _FakeTimerClock()
        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            settings = DriveSettings(
                realtime_stt_model=LOCAL_NEMOTRON_MODEL,
                realtime_stt_base_url=f"http://127.0.0.1:{port}",
            )
            stream = RealtimeTranscriptionStream(
                settings, on_partial=on_partial, on_final=on_final,
                silence_duration_s=5.0, transcript_idle_s=1.0, call_later=clock.call_later,
            )
            await stream.start()
            noisy = _tone_pcm16(1280, 650)
            # 4 deltas spaced 0.70 s apart (2.80 s > 1.0 s total, < 1.0 s between words):
            # must NOT cut off mid-sentence, then commits once 1.0 s passes after final word.
            for _ in range(len(words)):
                partial_seen.clear()
                await stream.send_audio(noisy, 16000, 1)
                await asyncio.wait_for(partial_seen.wait(), 2.0)
                clock.advance(0.70)
                self.assertEqual(commits, [])
            clock.advance(0.30)
            await asyncio.wait_for(done.wait(), 2.0)
            await stream.close()

        self.assertEqual(len(commits), 1)
        self.assertEqual(finals, ["please open the terminal"])

    async def test_long_dead_air_resets_silently_without_emitting_empty_final(self):
        commits = []
        finals = []
        reset_handled = asyncio.Event()
        speech_done = asyncio.Event()

        async def handler(ws):
            await ws.send(json.dumps({"type": "session.created", "id": "sess-dead"}))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "input_audio_buffer.commit" and msg.get("final") is True:
                    commits.append(msg)
                    if len(commits) == 1:
                        await ws.send(json.dumps({"type": "transcription.done", "text": ""}))
                    else:
                        await ws.send(json.dumps({"type": "transcription.done", "text": "next command"}))

        async def on_partial(text):
            if text == "" and len(commits) == 1:
                reset_handled.set()

        async def on_final(text):
            finals.append(text)
            speech_done.set()

        clock = _FakeTimerClock()
        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            settings = DriveSettings(
                realtime_stt_model=LOCAL_NEMOTRON_MODEL,
                realtime_stt_base_url=f"http://127.0.0.1:{port}",
            )
            stream = RealtimeTranscriptionStream(
                settings, on_partial=on_partial, on_final=on_final,
                silence_duration_s=0.55, max_idle_audio_s=0.80, call_later=clock.call_later,
            )
            await stream.start()
            ambient = _tone_pcm16(1280, 600)  # 80 ms at 600 RMS
            for _ in range(10):  # 0.80 s >= max_idle_audio_s
                await stream.send_audio(ambient, 16000, 1)
            await asyncio.wait_for(reset_handled.wait(), 2.0)
            self.assertEqual(finals, [])
            # Subsequent real speech still commits and emits cleanly.
            await stream.send_audio(_tone_pcm16(1280, 3000), 16000, 1)
            for _ in range(7):
                await stream.send_audio(ambient, 16000, 1)
            await asyncio.wait_for(speech_done.wait(), 2.0)
            await stream.close()

        self.assertEqual(len(commits), 2)
        self.assertEqual(finals, ["next command"])

    async def test_transcript_idle_commit_waits_for_inflight_append_accounting(self):
        wire = []
        usage_events = []
        finals = []
        append2_paused = asyncio.Event()
        release_drain = asyncio.Event()
        appends = 0

        class PausingWS:
            async def send(self, raw: str) -> None:
                nonlocal appends
                msg = json.loads(raw)
                wire.append(msg)
                if msg["type"] == "input_audio_buffer.append":
                    appends += 1
                    if appends == 2:
                        append2_paused.set()
                        await release_drain.wait()

            async def close(self) -> None:
                return None

        async def noop(_text):
            return None

        async def on_final(text):
            finals.append(text)

        clock = _FakeTimerClock()
        settings = DriveSettings(realtime_stt_model=LOCAL_NEMOTRON_MODEL)
        stream = RealtimeTranscriptionStream(
            settings, on_partial=noop, on_final=on_final,
            on_usage=lambda **kw: usage_events.append(kw),
            silence_duration_s=5.0, transcript_idle_s=1.0, call_later=clock.call_later,
        )
        stream.ws = PausingWS()
        stream._generation_open = True

        chunk = _tone_pcm16(1280, 600)  # 80 ms at 16 kHz
        await stream.send_audio(chunk, 16000, 1)
        await stream._handle_event({"type": "transcription.delta", "delta": "open"})

        # Pause append #2 mid-send (written to wire, awaiting drain), then fire the 1.0 s idle timer.
        append2_task = asyncio.create_task(stream.send_audio(chunk, 16000, 1))
        await asyncio.wait_for(append2_paused.wait(), 2.0)
        clock.advance(1.0)
        await asyncio.sleep(0)
        # Timer-driven commit must wait for append #2 accounting instead of committing only 0.08 s.
        self.assertIsNotNone(stream.commit_task)
        self.assertFalse(stream.commit_task.done())
        self.assertEqual([m["type"] for m in wire],
                         ["input_audio_buffer.append", "input_audio_buffer.append"])

        release_drain.set()
        await asyncio.wait_for(append2_task, 2.0)
        await asyncio.wait_for(stream.commit_task, 2.0)
        self.assertEqual([m["type"] for m in wire], [
            "input_audio_buffer.append", "input_audio_buffer.append", "input_audio_buffer.commit",
        ])
        self.assertTrue(wire[-1].get("final"))

        await stream._handle_event({"type": "transcription.done", "text": "open"})
        await stream.close()
        self.assertEqual(finals, ["open"])
        self.assertEqual(len(usage_events), 1)
        self.assertAlmostEqual(usage_events[0]["audio_seconds"], 0.16, places=6)

    async def test_fresh_transcript_delta_cancels_queued_idle_commit_under_send_lock(self):
        wire = []
        usage_events = []
        finals = []
        append2_paused = asyncio.Event()
        release_drain = asyncio.Event()
        appends = 0

        class PausingWS:
            async def send(self, raw: str) -> None:
                nonlocal appends
                msg = json.loads(raw)
                wire.append(msg)
                if msg["type"] == "input_audio_buffer.append":
                    appends += 1
                    if appends == 2:
                        append2_paused.set()
                        await release_drain.wait()

            async def close(self) -> None:
                return None

        async def noop(_text):
            return None

        async def on_final(text):
            finals.append(text)

        clock = _FakeTimerClock()
        settings = DriveSettings(realtime_stt_model=LOCAL_NEMOTRON_MODEL)
        stream = RealtimeTranscriptionStream(
            settings, on_partial=noop, on_final=on_final,
            on_usage=lambda **kw: usage_events.append(kw),
            silence_duration_s=5.0, transcript_idle_s=1.0, call_later=clock.call_later,
        )
        stream.ws = PausingWS()
        stream._generation_open = True

        chunk = _tone_pcm16(1280, 600)  # 80 ms at 16 kHz
        await stream.send_audio(chunk, 16000, 1)
        await stream._handle_event({"type": "transcription.delta", "delta": "open "})

        # Pause append #2 at drain, queue idle commit at t=1.0, then receive a new word at t=1.1.
        append2_task = asyncio.create_task(stream.send_audio(chunk, 16000, 1))
        await asyncio.wait_for(append2_paused.wait(), 2.0)
        clock.advance(1.0)
        await asyncio.sleep(0)
        stale_commit_task = stream.commit_task
        self.assertIsNotNone(stale_commit_task)

        clock.advance(0.1)
        await stream._handle_event({"type": "transcription.delta", "delta": "settings"})
        self.assertIsNotNone(stream.transcript_idle_timer)

        # Releasing append #2 must NOT send the stale t=1.0 commit or cancel the fresh t=2.1 timer.
        release_drain.set()
        await asyncio.wait_for(append2_task, 2.0)
        await asyncio.wait_for(stale_commit_task, 2.0)
        self.assertEqual([m["type"] for m in wire],
                         ["input_audio_buffer.append", "input_audio_buffer.append"])
        self.assertIsNotNone(stream.transcript_idle_timer)
        self.assertFalse(stream.transcript_idle_timer.cancelled)

        # Still no commit before t=2.1, then commits cleanly at t=2.1 with full 0.16 s accounted.
        clock.advance(0.9)
        await asyncio.sleep(0)
        self.assertEqual(len(wire), 2)
        clock.advance(0.1)
        await asyncio.wait_for(stream.commit_task, 2.0)
        self.assertEqual([m["type"] for m in wire], [
            "input_audio_buffer.append", "input_audio_buffer.append", "input_audio_buffer.commit",
        ])
        self.assertTrue(wire[-1].get("final"))

        await stream._handle_event({"type": "transcription.done", "text": "open settings"})
        await stream.close()
        self.assertEqual(finals, ["open settings"])
        self.assertEqual(len(usage_events), 1)
        self.assertAlmostEqual(usage_events[0]["audio_seconds"], 0.16, places=6)

    async def test_fresh_partial_cancels_queued_dead_air_reset_under_send_lock(self):
        wire = []
        finals = []
        append_paused = asyncio.Event()
        release_drain = asyncio.Event()
        pause_next_append = False

        class PausingWS:
            async def send(self, raw: str) -> None:
                nonlocal pause_next_append
                msg = json.loads(raw)
                wire.append(msg)
                if msg["type"] == "input_audio_buffer.append" and pause_next_append:
                    pause_next_append = False
                    append_paused.set()
                    await release_drain.wait()

            async def close(self) -> None:
                return None

        async def noop(_text):
            return None

        async def on_final(text):
            finals.append(text)

        clock = _FakeTimerClock()
        settings = DriveSettings(realtime_stt_model=LOCAL_NEMOTRON_MODEL)
        stream = RealtimeTranscriptionStream(
            settings, on_partial=noop, on_final=on_final,
            silence_duration_s=0.55, transcript_idle_s=1.0, max_idle_audio_s=12.0,
            call_later=clock.call_later,
        )
        stream.ws = PausingWS()
        stream._generation_open = True

        # 11.84 s silence + 160 ms speech hits the 12.0 s dead-air threshold and queues reset,
        # while the next back-to-back append acquires _send_lock and pauses at drain.
        silent = _silence_pcm16(1280)      # 80 ms at 0 RMS
        speech = _tone_pcm16(1280, 2500)   # 80 ms at 2500 RMS
        for _ in range(148):
            await stream.send_audio(silent, 16000, 1)
        await stream.send_audio(speech, 16000, 1)

        async def send_threshold_then_pause():
            nonlocal pause_next_append
            await stream.send_audio(speech, 16000, 1)  # 12.0 s -> queues stale reset task
            pause_next_append = True
            await stream.send_audio(speech, 16000, 1)  # acquires _send_lock before reset runs

        append_task = asyncio.create_task(send_threshold_then_pause())
        await asyncio.wait_for(append_paused.wait(), 2.0)
        stale_reset_task = stream.commit_task
        self.assertIsNotNone(stale_reset_task)
        await asyncio.sleep(0)  # Let stale_reset_task block on _send_lock.
        await stream._handle_event({"type": "transcription.delta", "delta": "open"})
        self.assertEqual(stream.vad.idle_audio_s, 0.0)
        self.assertIsNotNone(stream.transcript_idle_timer)

        # Releasing the append must NOT send the stale dead-air reset or cancel the idle timer.
        release_drain.set()
        await asyncio.wait_for(append_task, 2.0)
        await asyncio.wait_for(stale_reset_task, 2.0)
        self.assertFalse(any(m["type"] == "input_audio_buffer.commit" for m in wire))
        self.assertIsNotNone(stream.transcript_idle_timer)
        self.assertFalse(stream.transcript_idle_timer.cancelled)

        # Utterance still commits cleanly after transcript_idle_s.
        clock.advance(1.0)
        await asyncio.wait_for(stream.commit_task, 2.0)
        self.assertEqual(wire[-1], {"type": "input_audio_buffer.commit", "final": True})
        await stream._handle_event({"type": "transcription.done", "text": "open"})
        await stream.close()
        self.assertEqual(finals, ["open"])

    def test_adaptive_endpoint_preserves_speech_and_floor_adaptation(self):
        # 1. Immediate speech at 1200 RMS (240 ms) followed by 560 ms at 0 RMS must commit at 0.55 s.
        vad1 = AdaptiveEndpoint(silence_duration_s=0.55, base_rms=300.0)
        for _ in range(3):
            self.assertIsNone(vad1.feed(1200.0, 0.08))
        for _ in range(6):
            self.assertIsNone(vad1.feed(0.0, 0.08))
        self.assertEqual(vad1.feed(0.0, 0.08), "commit")

        # 2. 400 ms at 600 RMS + 2.0 s at 2500 RMS + 560 ms at 600 RMS must keep floor ~600 and commit.
        vad2 = AdaptiveEndpoint(silence_duration_s=0.55, base_rms=300.0)
        for _ in range(5):
            self.assertIsNone(vad2.feed(600.0, 0.08))
        self.assertGreaterEqual(vad2.floor, 550.0)
        for _ in range(25):
            self.assertIsNone(vad2.feed(2500.0, 0.08))
        self.assertTrue(vad2.has_speech)
        self.assertLess(vad2.floor, 700.0)
        for _ in range(6):
            self.assertIsNone(vad2.feed(600.0, 0.08))
        self.assertEqual(vad2.feed(600.0, 0.08), "commit")

        # 3. Clean quiet frames respect custom base_rms.
        vad3 = AdaptiveEndpoint(silence_duration_s=0.20, base_rms=800.0, max_idle_audio_s=10.0)
        self.assertIsNone(vad3.feed(0.0, 0.05))
        self.assertEqual(vad3.threshold, 800.0)
        self.assertIsNone(vad3.feed(700.0, 0.05))
        self.assertFalse(vad3.has_speech)
        self.assertIsNone(vad3.feed(1200.0, 0.05))
        self.assertTrue(vad3.has_speech)
        for _ in range(3):
            self.assertIsNone(vad3.feed(0.0, 0.05))
        self.assertEqual(vad3.feed(0.0, 0.05), "commit")

        # 4. Low initial seed (0 RMS) followed by steady 600 RMS ambient adapts up and commits speech.
        vad4 = AdaptiveEndpoint(silence_duration_s=0.55, base_rms=300.0)
        self.assertIsNone(vad4.feed(0.0, 0.08))
        for _ in range(63):  # 5.04 s at 600 RMS
            self.assertIsNone(vad4.feed(600.0, 0.08))
        self.assertGreaterEqual(vad4.floor, 550.0)
        self.assertFalse(vad4.has_speech)
        for _ in range(5):  # 400 ms at 2500 RMS
            self.assertIsNone(vad4.feed(2500.0, 0.08))
        self.assertTrue(vad4.has_speech)
        for _ in range(6):
            self.assertIsNone(vad4.feed(600.0, 0.08))
        self.assertEqual(vad4.feed(600.0, 0.08), "commit")

        # 5. Sustained speech at 1200 RMS after 0 RMS seed still commits on 560 ms silence.
        vad5 = AdaptiveEndpoint(silence_duration_s=0.55, base_rms=300.0)
        self.assertIsNone(vad5.feed(0.0, 0.08))
        for _ in range(25):  # 2.0 s at 1200 RMS
            self.assertIsNone(vad5.feed(1200.0, 0.08))
        for _ in range(6):
            self.assertIsNone(vad5.feed(0.0, 0.08))
        self.assertEqual(vad5.feed(0.0, 0.08), "commit")

        # 6. Soft speech at 1400 RMS over 600 RMS ambient still commits on return to 600 RMS.
        vad6 = AdaptiveEndpoint(silence_duration_s=0.55, base_rms=300.0)
        for _ in range(5):
            self.assertIsNone(vad6.feed(600.0, 0.08))
        for _ in range(20):  # 1.6 s at 1400 RMS
            self.assertIsNone(vad6.feed(1400.0, 0.08))
        for _ in range(6):
            self.assertIsNone(vad6.feed(600.0, 0.08))
        self.assertEqual(vad6.feed(600.0, 0.08), "commit")

        # 7. Fast downward adaptation when confirmed ambient floor drops.
        vad7 = AdaptiveEndpoint(silence_duration_s=0.20, base_rms=300.0)
        for _ in range(5):
            vad7.feed(600.0, 0.08)
        vad7.reset_utterance()
        self.assertGreaterEqual(vad7.floor, 550.0)
        for _ in range(6):
            vad7.feed(50.0, 0.05)
        self.assertLess(vad7.floor, 200.0)


class _FakeTimerHandle:
    def __init__(self, deadline: float, callback) -> None:
        self.deadline = deadline
        self.callback = callback
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class _FakeTimerClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.handles: list[_FakeTimerHandle] = []

    def call_later(self, delay: float, callback) -> _FakeTimerHandle:
        handle = _FakeTimerHandle(self.now + delay, callback)
        self.handles.append(handle)
        return handle

    def advance(self, seconds: float) -> None:
        self.now += seconds
        while True:
            due = [h for h in self.handles if not h.cancelled and h.deadline <= self.now + 1e-9]
            if not due:
                break
            due.sort(key=lambda h: h.deadline)
            handle = due[0]
            self.handles.remove(handle)
            handle.callback()


class IsForMeAndSessionStreamingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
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

    async def test_evaluate_addressed_supports_openai_gemini_compatible_and_local(self):
        # 1. OpenAI native /v1/decisions.
        seen_urls = []

        def openai_transport(request):
            seen_urls.append(str(request.url))
            body = json.loads(request.content)
            self.assertEqual(body["questions"][0]["name"], "is_for_me")
            return httpx.Response(200, json={"answers": [{"name": "is_for_me", "probability": 0.12}]})

        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-oai"}, clear=True):
            async with httpx.AsyncClient(transport=httpx.MockTransport(openai_transport)) as client:
                res = await evaluate_addressed(
                    client, DriveSettings(decision_model="openai:gpt-6-luna"),
                    transcript="hey guys what do you want for lunch",
                    instruction_context=[], awaiting_input=False, jpeg=b"jpg",
                )
        self.assertFalse(res)
        self.assertEqual(seen_urls[-1], OPENAI_DECISIONS_URL)

        # 2. Gemini native /v1beta/decisions.
        def gemini_transport(request):
            seen_urls.append(str(request.url))
            body = json.loads(request.content)
            self.assertEqual(body["questions"]["is_for_me"]["type"], "noul")
            return httpx.Response(200, json={"answers": {"is_for_me": {"noul": 0.94, "confidence": 0.9}}})

        with patch.dict(os.environ, {"GEMINI_API_KEY": "gem-key"}, clear=True):
            async with httpx.AsyncClient(transport=httpx.MockTransport(gemini_transport)) as client:
                res = await evaluate_addressed(
                    client, DriveSettings(decision_model="gemini:gemini-decision-2"),
                    transcript="click the export button",
                    instruction_context=[], awaiting_input=False, jpeg=b"jpg",
                )
        self.assertTrue(res)
        self.assertEqual(seen_urls[-1], GEMINI_DECISIONS_URL)

        # 3. OpenAI-compatible structured JSON never sends server keys.
        def compat_transport(request):
            self.assertNotIn("authorization", {k.lower() for k in request.headers})
            payload = '{"answers": {"is_for_me": {"value": false, "confidence": 0.9}}}'
            return httpx.Response(200, json={"choices": [{"message": {"content": payload}}]})

        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-never"}, clear=True):
            async with httpx.AsyncClient(transport=httpx.MockTransport(compat_transport)) as client:
                res = await evaluate_addressed(
                    client,
                    DriveSettings(decision_model="openai-compatible:judge",
                                  decision_base_url="https://judge.example.test/v1"),
                    transcript="hmm interesting",
                    instruction_context=[], awaiting_input=False, jpeg=b"jpg",
                )
        self.assertFalse(res)

        # 4. Offline local heuristic filters side chatter and passes commands/questions/answers.
        local_settings = DriveSettings(decision_model="local")
        async with httpx.AsyncClient() as client:
            self.assertFalse(await evaluate_addressed(
                client, local_settings, transcript="I was just thinking about dinner",
                instruction_context=[], awaiting_input=False, jpeg=b"",
            ))
            self.assertFalse(await evaluate_addressed(
                client, local_settings, transcript="um",
                instruction_context=[], awaiting_input=False, jpeg=b"",
            ))
            self.assertTrue(await evaluate_addressed(
                client, local_settings, transcript="scroll down",
                instruction_context=[], awaiting_input=False, jpeg=b"",
            ))
            for shortcut in ("left", "right", "up", "down", "enter", "escape", "backspace", "undo",
                             "close window"):
                self.assertTrue(await evaluate_addressed(
                    client, local_settings, transcript=shortcut,
                    instruction_context=[], awaiting_input=False, jpeg=b"",
                ), shortcut)
            self.assertTrue(await evaluate_addressed(
                client, local_settings, transcript="what is open right now?",
                instruction_context=[], awaiting_input=False, jpeg=b"",
            ))
            self.assertTrue(await evaluate_addressed(
                client, local_settings, transcript="the second one",
                instruction_context=[], awaiting_input=True, jpeg=b"",
            ))

    async def test_session_streaming_audio_captions_gate_and_cleanup(self):
        async def handler(ws):
            await ws.send(json.dumps({"type": "session.created"}))
            step = 0
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "input_audio_buffer.commit" and msg.get("final") is True:
                    step += 1
                    if step == 1:
                        await ws.send(json.dumps({"type": "transcription.delta", "delta": "just thinking"}))
                        await ws.send(json.dumps({
                            "type": "transcription.done",
                            "text": "just thinking aloud",
                        }))
                    else:
                        await ws.send(json.dumps({"type": "transcription.delta", "delta": "left"}))
                        await ws.send(json.dumps({"type": "transcription.done", "text": "left"}))

        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            saved = DriveSettings(
                decision_model="local",
                realtime_stt_model=LOCAL_VOXTRAL_MODEL,
                realtime_stt_base_url=f"http://127.0.0.1:{port}",
            ).model_dump_json()
            self.hub.runtime.db.get_setting.return_value = saved

            await self.session.start()
            starts = [m for m in self.sent if m["type"] == "drive_start"]
            self.assertTrue(starts[-1]["live_audio"])

            # 1. Side chatter is captioned live, then silently ignored (no clicks/planner/errors).
            planner_calls = []

            async def fail_planner(*args):
                planner_calls.append(args)
                yield 'done "nope"\n'

            with patch("partyline.desktop_drive_loop.stream_plan", fail_planner):
                meta, data = decode_binary(packet(
                    2, _tone_pcm16(320), session_id=self.session.id,
                    sample_rate=16000, channels=1, format="pcm16", final=True, stream=True,
                ))
                await self.session.audio_chunk(meta, data)
                for _ in range(30):
                    if self.session.result is not None and self.session.audio_stream._hf_worker is None:
                        break
                    await asyncio.sleep(0.02)
                self.assertIsNotNone(self.session.result)
                self.assertEqual(self.session.result.status, "ignored")
                self.assertEqual(self.session.caption, "")
                self.assertEqual(planner_calls, [])
                self.assertEqual([m for m in self.sent if m["type"] == "drive_cmd"], [])
                self.assertEqual(self.session.view()["messages"], [])
                self.assertTrue(any(m.get("caption") == "just thinking"
                                    for m in self.sent if m["type"] == "drive_hud"))

                # 2. Addressed command ("left") passes is_for_me and executes instant shortcut!
                meta2, data2 = decode_binary(packet(
                    2, _tone_pcm16(320), session_id=self.session.id,
                    sample_rate=16000, channels=1, format="pcm16", final=True, stream=True,
                ))
                await self.session.audio_chunk(meta2, data2)
                for _ in range(30):
                    if self.session.task is not None and self.session.task.done():
                        break
                    await asyncio.sleep(0.02)
                await self.session.task
                self.assertEqual(self.session.result.status, "done")
                cmds = [m for m in self.sent if m["type"] == "drive_cmd"]
                self.assertEqual(len(cmds), 1)
                self.assertEqual((cmds[0]["verb"], cmds[0]["args"]), ("press", {"key": "left"}))

            # 3. Hands-free toggle off (cancel=True) cleanly closes the realtime WS.
            stream_ref = self.session.audio_stream.stream
            self.assertIsNotNone(stream_ref)
            cancel_meta, cancel_data = decode_binary(packet(
                2, b"", session_id=self.session.id,
                sample_rate=16000, channels=1, format="pcm16", final=False, cancel=True, stream=True,
            ))
            await self.session.audio_chunk(cancel_meta, cancel_data)
            self.assertTrue(stream_ref.closed)
            self.assertIsNone(self.session.audio_stream.stream)

    async def test_hands_free_batch_audio_runs_gate_while_typed_and_ptt_bypass_it(self):
        saved = DriveSettings(decision_model="fake:ignore").model_dump_json()
        self.hub.runtime.db.get_setting.return_value = saved

        # 1. Helper hands-free batch audio take is gated by is_for_me -> ignored cleanly.
        with patch("partyline.desktop_drive_audio_stream.transcribe", return_value="scroll down"):
            meta, data = decode_binary(packet(
                2, _tone_pcm16(160), session_id=self.session.id,
                sample_rate=16000, channels=1, format="pcm16", final=True, hands_free=True,
            ))
            await self.session.audio_chunk(meta, data)
            await self.session.audio_stream.wait_hands_free()
        self.assertEqual(self.session.result.status, "ignored")
        self.assertEqual([m for m in self.sent if m["type"] == "drive_cmd"], [])
        self.assertEqual(self.session.view()["messages"], [])

        # 2. Push-to-talk (hands_free=False) bypasses is_for_me even when decision model returns ignore.
        with patch("partyline.desktop_drive_loop.transcribe", return_value="scroll down"):
            meta, data = decode_binary(packet(
                2, _tone_pcm16(160), session_id=self.session.id,
                sample_rate=16000, channels=1, format="pcm16", final=True, hands_free=False,
            ))
            await self.session.audio_chunk(meta, data)
            await self.session.task
        self.assertTrue(self.session.result.ok)
        self.assertEqual(self.session.result.status, "done")
        self.assertEqual(len([m for m in self.sent if m["type"] == "drive_cmd"]), 1)

        # 3. Explicit typed web text bypasses is_for_me even when decision model returns ignore.
        res = await self.session.run(text="enter")
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "done")
        self.assertEqual(len([m for m in self.sent if m["type"] == "drive_cmd"]), 2)

    async def test_stop_closes_active_realtime_stream(self):
        fake_stream = Mock()
        fake_stream.start = Mock(side_effect=lambda: asyncio.sleep(0))
        fake_stream.send_audio = Mock(side_effect=lambda *a, **kw: asyncio.sleep(0))
        fake_stream.has_pending_audio = True
        closed = False

        async def do_close():
            nonlocal closed
            closed = True

        fake_stream.close = do_close
        self.hub.runtime.db.get_setting.return_value = DriveSettings(
            realtime_stt_model=LOCAL_VOXTRAL_MODEL,
            realtime_stt_base_url="http://127.0.0.1:8123",
        ).model_dump_json()

        with patch("partyline.desktop_drive_audio_stream.create_realtime_stream", return_value=fake_stream):
            meta, data = decode_binary(packet(
                2, _tone_pcm16(160), session_id=self.session.id,
                sample_rate=16000, channels=1, format="pcm16", final=False, stream=True,
            ))
            await self.session.audio_chunk(meta, data)
            for _ in range(20):
                if self.session.audio_stream.stream is fake_stream:
                    break
                await asyncio.sleep(0.01)
            self.assertIs(self.session.audio_stream.stream, fake_stream)
            await self.session.stop("Disconnected", True)
        self.assertTrue(closed)
        self.assertIsNone(self.session.audio_stream.stream)
        self.assertTrue(any(m["type"] == "drive_overlay" and m["action"] == "clear" for m in self.sent))
        # Ensure factory function is importable and constructs a stream.
        s = create_realtime_stream(
            DriveSettings(realtime_stt_model=LOCAL_VOXTRAL_MODEL),
            on_partial=lambda _t: asyncio.sleep(0),
            on_final=lambda _t: asyncio.sleep(0),
            on_error=lambda _m: asyncio.sleep(0),
        )
        self.assertIsInstance(s, RealtimeTranscriptionStream)

    async def test_stop_during_startup_does_not_leak_stream_or_gpu_lease(self):
        # Deterministic race reproduction: disconnect while provider stream.start() is mid-flight,
        # and verify audio_chunk returns immediately without blocking the helper receive loop.
        sup = LocalRealtimeSupervisor(idle_stop_s=10.0)
        acquired = []
        released = []

        async def fake_acquire(model, base_url, *, on_status=None):
            acquired.append(model)
            return model

        async def fake_release(key):
            released.append(key)

        sup.acquire = fake_acquire
        sup.release = fake_release
        self.hub.realtime_supervisor = sup
        self.hub.runtime.db.get_setting.return_value = DriveSettings(
            realtime_stt_model=LOCAL_VOXTRAL_MODEL,
            realtime_stt_base_url="http://127.0.0.1:8123",
        ).model_dump_json()

        start_entered = asyncio.Event()
        allow_start = asyncio.Event()
        stream_closed = asyncio.Event()
        audio_sent = []

        class GatedStream:
            closed = False
            has_pending_audio = False

            async def start(self):
                start_entered.set()
                await allow_start.wait()

            async def send_audio(self, *args, **kwargs):
                audio_sent.append(args)

            async def close(self):
                self.closed = True
                stream_closed.set()

        gated = GatedStream()
        with patch("partyline.desktop_drive_audio_stream.create_realtime_stream", return_value=gated):
            meta, data = decode_binary(packet(
                2, _tone_pcm16(160), session_id=self.session.id,
                sample_rate=16000, channels=1, format="pcm16", final=False, stream=True,
            ))
            # audio_chunk must return immediately even while startup is gated.
            await asyncio.wait_for(self.session.audio_chunk(meta, data), 0.2)
            await asyncio.wait_for(start_entered.wait(), 1.0)
            stop_task = asyncio.create_task(self.session.stop("Emergency stop", True))
            allow_start.set()
            await asyncio.wait_for(stop_task, 1.0)

        self.assertIsNone(self.session.audio_stream.stream)
        self.assertIsNone(self.session.audio_stream.lease_key)
        self.assertTrue(gated.closed)
        self.assertEqual(audio_sent, [])
        self.assertEqual(acquired, [LOCAL_VOXTRAL_MODEL])
        self.assertEqual(released, [LOCAL_VOXTRAL_MODEL])

    async def test_startup_buffer_preserves_strict_fifo_order_under_slow_writes(self):
        self.hub.runtime.db.get_setting.return_value = DriveSettings(
            realtime_stt_model=LOCAL_VOXTRAL_MODEL,
            realtime_stt_base_url="http://127.0.0.1:8123",
        ).model_dump_json()
        first_write = asyncio.Event()
        allow_first = asyncio.Event()
        delivered = []
        done = asyncio.Event()

        class SlowStream:
            closed = False
            has_pending_audio = True

            async def start(self):
                await asyncio.sleep(0)

            async def send_audio(self, data, rate, channels, *, final=False):
                delivered.append(data)
                if len(delivered) == 1:
                    first_write.set()
                    await allow_first.wait()
                if len(delivered) == 3:
                    done.set()

            async def close(self):
                self.closed = True

        with patch("partyline.desktop_drive_audio_stream.create_realtime_stream", return_value=SlowStream()):
            for chunk in (b"1111", b"2222"):
                meta, data = decode_binary(packet(
                    2, chunk, session_id=self.session.id,
                    sample_rate=16000, channels=1, format="pcm16", final=False, stream=True,
                ))
                await self.session.audio_chunk(meta, data)
            await asyncio.wait_for(first_write.wait(), 1.0)
            meta3, data3 = decode_binary(packet(
                2, b"3333", session_id=self.session.id,
                sample_rate=16000, channels=1, format="pcm16", final=False, stream=True,
            ))
            await self.session.audio_chunk(meta3, data3)
            allow_first.set()
            await asyncio.wait_for(done.wait(), 1.0)
            await self.session.stop("Done", True)

        self.assertEqual(delivered, [b"1111", b"2222", b"3333"])

    async def test_batch_hands_free_onset_and_side_chatter_do_not_pause_active_directive(self):
        self.session.owner = Owner(
            owner_label="agent-1", device_id="d", user_id=1, conv_id="c", attachment_id="att-1",
        )
        self.hub.runtime.db.get_setting.return_value = DriveSettings(decision_model="local").model_dump_json()
        in_plan = asyncio.Event()
        finish_plan = asyncio.Event()

        async def slow_plan(*args):
            in_plan.set()
            await finish_plan.wait()
            yield 'done "Finished safely"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", slow_plan), \
                patch("partyline.desktop_drive_audio_stream.transcribe", return_value="just thinking aloud"):
            run_task = asyncio.create_task(self.session.run(text="check screen"))
            await asyncio.wait_for(in_plan.wait(), 1.0)

            # 1. Empty Hands-Free onset packet must NOT pause active directive or transfer ownership.
            onset_meta, onset_data = decode_binary(packet(
                2, b"", session_id=self.session.id,
                sample_rate=16000, channels=1, format="pcm16", final=False, hands_free=True,
            ))
            await self.session.audio_chunk(onset_meta, onset_data)
            self.assertTrue(self.session.busy)
            self.assertFalse(self.session.result.paused_by_user)
            self.assertEqual(self.session.owner.attachment_id, "att-1")

            # 2. Finalizing side chatter leaves active directive running and completes normally.
            fin_meta, fin_data = decode_binary(packet(
                2, _tone_pcm16(160), session_id=self.session.id,
                sample_rate=16000, channels=1, format="pcm16", final=True, hands_free=True,
            ))
            await self.session.audio_chunk(fin_meta, fin_data)
            await asyncio.sleep(0.05)
            self.assertTrue(self.session.busy)
            self.assertEqual(self.session.owner.attachment_id, "att-1")

            finish_plan.set()
            res = await asyncio.wait_for(run_task, 1.0)
            self.assertTrue(res.ok)
            self.assertFalse(res.paused_by_user)
            self.assertEqual(res.summary, "Finished safely")
            self.assertEqual(self.session.owner.attachment_id, "att-1")

    async def test_hands_free_cancel_aborts_pending_decision_in_stream_and_batch_modes(self):
        # 1. Stream cancel while idle Decision is pending must prevent delayed key injection.
        gate_entered = asyncio.Event()
        release_gate = asyncio.Event()

        async def gated_decision(*args, **kwargs):
            gate_entered.set()
            await release_gate.wait()
            return True

        with patch("partyline.desktop_drive_audio_stream.evaluate_addressed", gated_decision):
            await self.session.audio_stream._on_final("enter")
            await asyncio.wait_for(gate_entered.wait(), 1.0)
            cancel_meta, cancel_data = decode_binary(packet(
                2, b"", session_id=self.session.id,
                sample_rate=16000, channels=1, format="pcm16", final=False, cancel=True, stream=True,
            ))
            await self.session.audio_chunk(cancel_meta, cancel_data)
            release_gate.set()
            await asyncio.sleep(0.05)
        self.assertEqual([m for m in self.sent if m["type"] == "drive_cmd"], [])

        # 2. Batch Hands-Free cancel while Decision is pending also prevents key injection.
        gate_entered.clear()
        release_gate.clear()
        with patch("partyline.desktop_drive_audio_stream.transcribe", return_value="enter"), \
                patch("partyline.desktop_drive_audio_stream.evaluate_addressed", gated_decision):
            meta, data = decode_binary(packet(
                2, _tone_pcm16(160), session_id=self.session.id,
                sample_rate=16000, channels=1, format="pcm16", final=True, hands_free=True,
            ))
            await self.session.audio_chunk(meta, data)
            await asyncio.wait_for(gate_entered.wait(), 1.0)
            cancel_meta, cancel_data = decode_binary(packet(
                2, b"", session_id=self.session.id,
                sample_rate=16000, channels=1, format="pcm16", final=False, cancel=True, hands_free=True,
            ))
            await self.session.audio_chunk(cancel_meta, cancel_data)
            release_gate.set()
            await asyncio.sleep(0.05)
        self.assertEqual([m for m in self.sent if m["type"] == "drive_cmd"], [])

    async def test_busy_hands_free_preserves_utterance_order_under_out_of_order_decisions(self):
        in_plan = asyncio.Event()

        async def slow_plan(*args):
            in_plan.set()
            await asyncio.Event().wait()
            yield 'done "never"\n'

        seen_order = []

        async def slow_first_decision(_client, _settings, *, transcript, **kwargs):
            seen_order.append(transcript)
            if transcript == "right":
                await asyncio.sleep(0.05)
            return True

        with patch("partyline.desktop_drive_loop.stream_plan", slow_plan), \
                patch("partyline.desktop_drive_audio_stream.evaluate_addressed", slow_first_decision):
            active_task = asyncio.create_task(self.session.run(text="slow work"))
            await asyncio.wait_for(in_plan.wait(), 1.0)
            await self.session.audio_stream._on_final("right")
            await self.session.audio_stream._on_final("enter")
            await asyncio.wait_for(self.session.audio_stream.wait_hands_free(), 2.0)
            await asyncio.wait_for(active_task, 1.0)

        self.assertEqual(seen_order, ["right", "enter"])
        keys = [m["args"]["key"] for m in self.sent if m["type"] == "drive_cmd"]
        self.assertEqual(keys, ["right", "enter"])

    async def test_orderly_provider_close_before_done_cleans_up_stream_lease_and_notifies_hud(self):
        got_final = asyncio.Event()

        async def closing_handler(ws):
            await ws.send(json.dumps({"type": "session.created"}))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "input_audio_buffer.commit" and msg.get("final") is True:
                    got_final.set()
                    return  # Normal orderly WebSocket close without sending transcription.done

        sup = LocalRealtimeSupervisor(idle_stop_s=10.0)
        released = []

        async def fake_acquire(model, base_url, *, on_status=None):
            return model

        async def fake_release(key):
            released.append(key)

        sup.acquire = fake_acquire
        sup.release = fake_release
        self.hub.realtime_supervisor = sup

        async with websockets.serve(closing_handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            self.hub.runtime.db.get_setting.return_value = DriveSettings(
                realtime_stt_model=LOCAL_VOXTRAL_MODEL,
                realtime_stt_base_url=f"http://127.0.0.1:{port}",
            ).model_dump_json()
            meta, data = decode_binary(packet(
                2, _tone_pcm16(800, 6000), session_id=self.session.id,
                sample_rate=16000, channels=1, format="pcm16", final=True, stream=True,
            ))
            await self.session.audio_chunk(meta, data)
            await asyncio.wait_for(got_final.wait(), 2.0)
            for _ in range(40):
                if self.session.audio_stream.stream is None and released:
                    break
                await asyncio.sleep(0.02)

        self.assertIsNone(self.session.audio_stream.stream)
        self.assertIsNone(self.session.audio_stream.lease_key)
        self.assertEqual(released, [LOCAL_VOXTRAL_MODEL])
        self.assertTrue(any(
            m["type"] == "drive_hud" and "closed" in m["text"].lower() for m in self.sent
        ))

    async def test_short_vad_take_discard_does_not_cancel_prior_finalized_take(self):
        from partyline_helper.drive_audio import Microphone

        from partyline_helper.drive_vad import FRAME_BYTES, PAUSE
        from tests.test_helper_drive_media import tones

        mic = Microphone(self.session.id, None)
        mic.source = lambda: SimpleNamespace(start=lambda _s: None, stop=lambda: [])
        mic.toggle(lambda: None)
        mic.endpoint.feed(tones(4) + bytes(PAUSE * FRAME_BYTES))
        valid_packets = [packet for _, packet in mic.queue]
        self.assertTrue(decode_binary(valid_packets[-1])[0].final)
        mic.queue.clear()
        # Simulate an endpoint discarding an open take without shutting down the listener.
        mic.endpoint.feed(tones(3))
        self.assertTrue(mic.speaking)
        mic.endpoint.put(b"", cancel=True)
        discard_packets = [packet for _, packet in mic.queue]
        cancel, _ = decode_binary(discard_packets[-1])
        self.assertTrue(cancel.hands_free and cancel.cancel)
        self.assertFalse(cancel.final or cancel.stop_listening)

        gate_entered = asyncio.Event()
        release_gate = asyncio.Event()

        async def gated_decision(*args, **kwargs):
            gate_entered.set()
            await release_gate.wait()
            return True

        with patch("partyline.desktop_drive_audio_stream.transcribe", return_value="enter"), \
                patch("partyline.desktop_drive_audio_stream.evaluate_addressed", gated_decision):
            for raw in valid_packets:
                await self.session.audio_chunk(*decode_binary(raw))
            await asyncio.wait_for(gate_entered.wait(), 1.0)
            # Deliver the entire short discarded VAD take while "enter" is still awaiting Decision.
            for raw in discard_packets:
                await self.session.audio_chunk(*decode_binary(raw))
            release_gate.set()
            await asyncio.wait_for(self.session.audio_stream.wait_hands_free(), 2.0)

        keys = [m["args"]["key"] for m in self.sent if m["type"] == "drive_cmd"]
        self.assertEqual(keys, ["enter"])

    async def test_queued_hands_free_utterance_waits_for_prior_accepted_planner(self):
        plan_started = asyncio.Event()
        release_first = asyncio.Event()
        plan_order = []
        plan_cancelled = False

        async def fake_plan(_client, _settings, prompt, _jpeg):
            nonlocal plan_cancelled
            instr = json.loads(prompt)["instruction"]
            plan_order.append(("start", instr))
            if instr == "first plan":
                plan_started.set()
                try:
                    await release_first.wait()
                except asyncio.CancelledError:
                    plan_cancelled = True
                    raise
            plan_order.append(("end", instr))
            yield f'done "{instr} ok"\n'

        with patch("partyline.desktop_drive_loop.stream_plan", fake_plan), \
                patch("partyline.desktop_drive_audio_stream.evaluate_addressed", return_value=True):
            await self.session.audio_stream._on_final("first plan")
            await self.session.audio_stream._on_final("second plan")
            await asyncio.wait_for(plan_started.wait(), 1.0)
            await asyncio.sleep(0.05)
            # Second queued utterance must NOT cancel the first accepted planner directive!
            self.assertFalse(plan_cancelled)
            self.assertEqual(plan_order, [("start", "first plan")])
            release_first.set()
            await asyncio.wait_for(self.session.audio_stream.wait_hands_free(), 2.0)

        self.assertFalse(plan_cancelled)
        self.assertEqual(plan_order, [
            ("start", "first plan"), ("end", "first plan"),
            ("start", "second plan"), ("end", "second plan"),
        ])

    async def test_late_realtime_final_during_toggle_off_decision_cleanup_does_not_inject(self):
        send_second = asyncio.Event()
        second_sent = asyncio.Event()

        async def ws_handler(ws):
            await ws.send(json.dumps({"type": "session.created"}))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "input_audio_buffer.append":
                    await ws.send(json.dumps({"type": "transcription.done", "text": "right"}))
                    await send_second.wait()
                    await ws.send(json.dumps({"type": "transcription.done", "text": "enter"}))
                    second_sent.set()
                    return

        gate_entered = asyncio.Event()
        seen_decisions = []

        async def gated_decision(_client, _settings, *, transcript, **kwargs):
            seen_decisions.append(transcript)
            if transcript == "right":
                gate_entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    send_second.set()
                    await asyncio.wait_for(second_sent.wait(), 1.0)
                    await asyncio.sleep(0.03)  # Let _recv_loop process the late final while close() unwinds.
                    raise
            return True

        async with websockets.serve(ws_handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            self.hub.runtime.db.get_setting.return_value = DriveSettings(
                realtime_stt_model=LOCAL_VOXTRAL_MODEL,
                realtime_stt_base_url=f"http://127.0.0.1:{port}",
            ).model_dump_json()
            with patch("partyline.desktop_drive_audio_stream.evaluate_addressed", gated_decision):
                meta, data = decode_binary(packet(
                    2, _tone_pcm16(800, 6000), session_id=self.session.id,
                    sample_rate=16000, channels=1, format="pcm16", final=False, stream=True,
                ))
                await self.session.audio_chunk(meta, data)
                await asyncio.wait_for(gate_entered.wait(), 2.0)

                cancel_meta, cancel_data = decode_binary(packet(
                    2, b"", session_id=self.session.id,
                    sample_rate=16000, channels=1, format="pcm16", final=False, cancel=True, stream=True,
                ))
                await asyncio.wait_for(self.session.audio_chunk(cancel_meta, cancel_data), 2.0)
                await asyncio.sleep(0.05)

        self.assertEqual(seen_decisions, ["right"])
        self.assertEqual([m for m in self.sent if m["type"] == "drive_cmd"], [])
        self.assertIsNone(self.session.audio_stream._hf_worker)
        self.assertIsNone(self.session.audio_stream.stream)

    async def test_realtime_final_interrupted_during_caption_update_does_not_enqueue(self):
        caption_entered = asyncio.Event()
        release_caption = asyncio.Event()
        orig_set_caption = self.session.set_caption

        async def slow_caption(text: str):
            caption_entered.set()
            await release_caption.wait()
            await orig_set_caption(text)

        self.session.set_caption = slow_caption
        with patch("partyline.desktop_drive_audio_stream.evaluate_addressed", return_value=True):
            final_task = asyncio.create_task(self.session.audio_stream._on_final("enter"))
            await asyncio.wait_for(caption_entered.wait(), 1.0)
            await self.session.audio_stream.close(cancel_hands_free=True)
            release_caption.set()
            await asyncio.wait_for(final_task, 1.0)
            await asyncio.sleep(0.05)

        self.assertEqual([m for m in self.sent if m["type"] == "drive_cmd"], [])
        self.assertIsNone(self.session.audio_stream._hf_worker)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class LocalRealtimeSupervisorTests(unittest.IsolatedAsyncioTestCase):
    def test_loopback_target_and_launcher_resolution(self):
        self.assertEqual(loopback_target("http://127.0.0.1:8123"), ("127.0.0.1", 8123))
        self.assertEqual(loopback_target("ws://localhost:8124"), ("127.0.0.1", 8124))
        self.assertEqual(loopback_target("http://[::1]:8125"), ("::1", 8125))
        self.assertIsNone(loopback_target("https://remote.example.test"))

        with patch.dict(os.environ, {
            "PARTYLINE_NEMOTRON_REALTIME_CMD": "/bin/echo nemotron",
            "PARTYLINE_REALTIME_STT_LAUNCHERS": json.dumps({
                LOCAL_VOXTRAL_MODEL: ["/bin/echo", "voxtral"],
            }),
        }, clear=True):
            self.assertEqual(resolve_launcher(LOCAL_VOXTRAL_MODEL), ["/bin/echo", "voxtral"])
            self.assertEqual(resolve_launcher(LOCAL_NEMOTRON_MODEL), ["/bin/echo", "nemotron"])

    async def test_on_demand_spawn_idle_unload_reuse_and_shutdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "fake_server.py"
            script.write_text(
                "import os, signal, socket, time\n"
                "s = socket.socket()\n"
                "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
                "s.bind((os.environ['HOST'], int(os.environ['PORT'])))\n"
                "s.listen(5)\n"
                "signal.signal(signal.SIGTERM, lambda *a: (_ for _ in ()).throw(SystemExit(0)))\n"
                "while True:\n"
                "    time.sleep(0.5)\n"
            )
            port = _free_port()
            url = f"http://127.0.0.1:{port}"
            transitions = []
            statuses = []
            sup = LocalRealtimeSupervisor(
                on_change=lambda: transitions.append(
                    sup.state_for(LOCAL_NEMOTRON_MODEL)["state"]
                ),
                idle_stop_s=0.15,
                startup_timeout_s=5.0,
                stop_grace_s=1.0,
            )

            async def on_status(msg):
                statuses.append(msg)

            cmd = json.dumps({LOCAL_NEMOTRON_MODEL: [sys.executable, str(script)]})
            try:
                with patch.dict(os.environ, {"PARTYLINE_REALTIME_STT_LAUNCHERS": cmd}, clear=True):
                    lease = await sup.acquire(LOCAL_NEMOTRON_MODEL, url, on_status=on_status)
                    self.assertEqual(lease, LOCAL_NEMOTRON_MODEL)
                    self.assertEqual(statuses, ["Loading speech model…"])
                    self.assertEqual(sup.state_for(LOCAL_NEMOTRON_MODEL)["state"], "loaded")
                    self.assertIn("loading", transitions)
                    self.assertEqual(transitions[-1], "loaded")
                    self.assertTrue(await port_ready("127.0.0.1", port))
                    pid = sup._entries[LOCAL_NEMOTRON_MODEL].proc.pid

                    # Re-acquiring before idle timeout cancels unload and reuses same PID.
                    await sup.release(lease)
                    await asyncio.sleep(0.04)
                    lease2 = await sup.acquire(LOCAL_NEMOTRON_MODEL, url)
                    self.assertEqual(sup._entries[LOCAL_NEMOTRON_MODEL].proc.pid, pid)
                    await sup.release(lease2)

                    # After idle_stop_s with zero leases, process terminates and state returns to not_loaded.
                    for _ in range(40):
                        if sup.state_for(LOCAL_NEMOTRON_MODEL)["state"] == "not_loaded":
                            break
                        await asyncio.sleep(0.03)
                    self.assertEqual(sup.state_for(LOCAL_NEMOTRON_MODEL)["state"], "not_loaded")
                    self.assertFalse(await port_ready("127.0.0.1", port, timeout=0.05))
            finally:
                await sup.close()

    async def test_existing_external_server_is_not_killed_and_failed_launcher_sets_error(self):
        # 1. Existing user-managed server stays untouched on release() and close().
        server = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        sup = LocalRealtimeSupervisor(idle_stop_s=0.05, startup_timeout_s=2.0)
        try:
            states = await sup.refresh_states({LOCAL_VOXTRAL_MODEL: url})
            self.assertEqual(states[LOCAL_VOXTRAL_MODEL]["state"], "loaded")
            lease = await sup.acquire(LOCAL_VOXTRAL_MODEL, url)
            await sup.release(lease)
            await sup.close()
            self.assertTrue(await port_ready("127.0.0.1", port))
        finally:
            server.close()
            await server.wait_closed()

        # 2. Failing launcher transitions cleanly to error state and raises RealtimeSTTError.
        bad_port = _free_port()
        cmd = json.dumps({LOCAL_VOXTRAL_MODEL: [sys.executable, "-c", "import sys; sys.exit(2)"]})
        sup2 = LocalRealtimeSupervisor(startup_timeout_s=2.0)
        try:
            with patch.dict(os.environ, {"PARTYLINE_REALTIME_STT_LAUNCHERS": cmd}, clear=True):
                with self.assertRaises(RealtimeSTTError):
                    await sup2.acquire(LOCAL_VOXTRAL_MODEL, f"http://127.0.0.1:{bad_port}")
            state = sup2.state_for(LOCAL_VOXTRAL_MODEL)
            self.assertEqual(state["state"], "error")
            self.assertTrue(state["detail"])
        finally:
            await sup2.close()
