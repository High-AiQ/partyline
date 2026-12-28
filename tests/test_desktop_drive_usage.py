import asyncio
import io
import json
import time
import unittest
import wave
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from pydantic import ValidationError

from partyline.asr_backends import OpenAICompatible
from partyline.desktop_drive_decisions import ask_decisions, STEP_DONE_QUESTION
from partyline.desktop_drive_providers import stream_plan
from partyline.desktop_drive_realtime_stt import RealtimeTranscriptionStream
from partyline.desktop_drive_settings import DriveSettings, LOCAL_NEMOTRON_MODEL
from partyline.desktop_drive_stt import transcribe
from partyline.desktop_drive_tools import ToolCall, usage_hook
from partyline.desktop_drive_usage import (
    RateTable, backfill_default_rates, extract_provider_usage, record_usage, save_rates,
    session_usage, usage_summary,
)
from partyline.desktop_drive_usage_schema import MIGRATIONS
from tests.test_desktop_drive_routes import DesktopFixture
from tests.test_desktop_drive_engine import frame

PATH = "/api/desktop/usage"


class UsageTests(DesktopFixture):
    def test_replay_migration_and_pricing(self):
        for statement in MIGRATIONS:
            self.db._exec(statement)
        for vendor, model in (("openai", "gpt-4o-mini"), ("openai", "unknown"), ("local", "local")):
            record_usage(self.db, 1, "s", role="planner", vendor=vendor, model=model,
                         input_tokens=1000000, cached_tokens=500000, output_tokens=1000000)
        record_usage(self.db, 1, "t", role="stt", vendor="openai", model="gpt-4o-transcribe",
                     audio_seconds=60, output_tokens=-50)
        summary = usage_summary(self.db, 1)
        self.assertAlmostEqual(summary["totals"]["cost_usd"], .7125 + .006)
        self.assertEqual(summary["by_model"][0]["model"], "gpt-4o-mini")
        self.assertEqual(summary["by_role"]["stt"]["audio_seconds"], 60)
        self.assertEqual(summary["by_role"]["decision"]["calls"], 0)
        self.assertEqual(session_usage(self.db, 1, "s")["total_tokens"], 6000000)
        self.assertEqual(summary["totals"]["unpriced_calls"], 1)
        self.assertEqual({r["model"]: r["cost_usd"] for r in self.db._exec(
            "SELECT * FROM desktop_drive_usage WHERE vendor='local' OR priced=0")},
            {"unknown": None, "local": 0.})
        self.db._exec("UPDATE desktop_drive_usage SET ts=? WHERE session_id='s'", (time.time()-864000,))
        self.assertEqual(usage_summary(self.db, 1, "today")["totals"]["calls"], 1)
        self.assertEqual(usage_summary(self.db, 1, "7d")["totals"]["calls"], 1)
        self.assertEqual(usage_summary(self.db, 1, "30d")["totals"]["calls"], 4)

    def test_real_planner_loop_updates_session(self):
        DriveSettings(planner_model="fake:planner").save(self.db, 1)
        with self.helper() as (ws, _):
            sid = self.client.post("/api/desktop/connect").json()["session_id"]
            ws.send_bytes(frame(sid))
            result = self.client.post("/api/desktop/utterance", json={"text": "describe the screen"})
            self.assertTrue(result.json()["ok"], result.text)
            usage = self.client.get("/api/desktop/status").json()["active"]["usage"]
            self.assertEqual(usage["calls"], 1)
            self.assertTrue(usage["is_local"])
            self.assertEqual(usage["cost_usd"], 0.)

    def test_routes_isolation_repricing_and_reset(self):
        with self.helper():
            start = self.client.post("/api/desktop/connect").json()
            sid = start["session_id"]
            self.assertEqual(start["usage"]["calls"], 0)
            active = self.hub.drive.active

            def capture(**kwargs):
                self.client.portal.call(lambda: active.record_usage(**kwargs))

            for price in (.1, None):
                capture(role="decision", vendor="openrouter", model="a/b",
                        input_tokens=1000000, provider_cost_usd=price)
            first = self.client.get(PATH).json()
            self.assertEqual(first["session"]["cost_usd"], .1)
            self.assertEqual(first["session"]["unpriced_calls"], 1)
            other = self.client.get(PATH, headers=self.other).json()
            self.assertIsNone(other["session"])
            self.assertEqual(other["totals"]["calls"], 0)
            self.assertEqual(self.client.get(PATH, headers=self.agent).status_code, 403)
            self.assertEqual(self.client.get(PATH+"?window=all").status_code, 422)
            rates = {"rates": {"openrouter:a/b": {"input_per_1m": 2}}}
            updated = self.client.put(PATH+"/rates?window=today", json=rates).json()
            self.assertEqual(updated["window"], "today")
            self.assertEqual(updated["session"]["cost_usd"], 4)
            self.assertEqual(updated["totals"]["unpriced_calls"], 0)
            self.assertFalse(self.client.get(PATH, headers=self.other).json()["custom_rates"])
            capture(role="planner", vendor="openrouter", model="a/b",
                    input_tokens=1000000, provider_cost_usd=.5)
            self.assertEqual(active.view()["usage"]["cost_usd"], 6)
            self.client.delete(PATH, headers=self.other)
            restored = self.client.put(PATH+"/rates", json={"rates": {}}).json()
            self.assertEqual(restored["session"]["cost_usd"], .6)
            self.assertEqual(restored["session"]["unpriced_calls"], 1)
            self.assertEqual(self.client.delete(PATH).json(), {"ok": True})
            self.assertEqual(session_usage(self.db, active.owner.user_id, sid)["calls"], 0)

    def test_early_planner_close_stays_unpriced_even_after_rate_edits(self):
        # Gemini can dispatch a tool before the final usage chunk arrives.
        tool = {"name": "click", "args": {"x": 1, "y": 2}}
        events = [{"candidates": [{"content": {"parts": [{"functionCall": tool}]}}]},
                  {"usageMetadata": {"promptTokenCount": 42}}]
        data = "".join("data: " + json.dumps(e) + "\n\n" for e in events)
        settings = DriveSettings(planner_model="gemini:gemini-2.5-flash-lite")
        session = SimpleNamespace(record_usage=lambda **kw: record_usage(self.db, 1, "s", **kw))

        async def replan():
            transport = httpx.MockTransport(lambda request: httpx.Response(200, text=data))
            async with httpx.AsyncClient(transport=transport) as client:
                stream = stream_plan(client, settings, "prompt", b"", on_usage=usage_hook(session, settings))
                async with aclosing(stream):
                    self.assertEqual(await anext(stream), ToolCall(**tool))

        with patch("partyline.desktop_drive_providers.key_for", return_value="key"):
            asyncio.run(replan())
            self.assertEqual(session_usage(self.db, 1, "s")["unpriced_calls"], 1)
            save_rates(self.db, 1, RateTable(rates={settings.planner_model: {"input_per_1m": 2}}))
            asyncio.run(replan())
        self.assertEqual(session_usage(self.db, 1, "s")["calls"], 2)
        self.assertEqual(session_usage(self.db, 1, "s")["unpriced_calls"], 2)
        self.assertTrue(all(row["cost_usd"] is None for row in self.db._exec(
            "SELECT cost_usd FROM desktop_drive_usage")))

    def test_validation_and_clamping(self):
        for invalid in (True, "1", -1, float("nan"), float("inf")):
            with self.assertRaises(ValidationError):
                RateTable(rates={"openai:model": {"input_per_1m": invalid}})
        for rates in ({"a:"+"x"*159: {}}, {"bad": {}}, {f"a:m{i}": {} for i in range(101)},
                      {"a:m": {"bad": 0}}):
            self.assertEqual(self.client.put(PATH+"/rates", json={"rates": rates}).status_code, 422)
        invalid = b'{"rates":{"a:m":{"input_per_1m":1e400}}}'
        self.assertEqual(self.client.put(PATH+"/rates", content=invalid).status_code, 422)
        save_rates(self.db, 1, RateTable(rates={"openai:m": {"output_per_1m": 2}}))
        record_usage(self.db, 1, "s", role="planner", vendor="openai", model="m",
                     input_tokens=5, cached_tokens=10, output_tokens=500000, audio_seconds=float("nan"))
        totals = session_usage(self.db, 1, "s")
        self.assertEqual((totals["cost_usd"], totals["cached_tokens"], totals["audio_seconds"]), (1, 5, 0))
        record_usage(None, 1, "s", role="stt", vendor="local", model="local")

    def test_latest_preset_default_rates(self):
        expected = {
            ("openai", "gpt-6-luna"): .555,
            ("openai", "gpt-6.1-terra"): 5.525,
            ("openai", "gpt-6.2-sol"): 11.05,
            ("openai", "gpt-6.3-astra"): 44.20,
            ("anthropic", "claude-haiku-5-5"): .5525,
            ("gemini", "gemini-4-hydrogen"): 8.2875,
            ("gemini", "gemini-helium"): 8.2875,
            ("gemini", "gemini-4-neon"): 16.575,
            ("openrouter", "qwen/qwen4-35b-a3b"): .161,
            ("openrouter", "deepseek/deepseek-v4.1-flash-1214"): .111,
            ("openrouter", "google/gemini-4-hydrogen"): 8.2875,
            ("openrouter", "google/gemini-helium"): 8.2875,
        }
        for (vendor, model), cost in expected.items():
            sid = f"{vendor}:{model}"
            record_usage(self.db, 1, sid, role="planner", vendor=vendor, model=model,
                         input_tokens=1_000_000, cached_tokens=500_000, output_tokens=1_000_000)
            totals = session_usage(self.db, 1, sid)
            self.assertEqual((totals["priced_calls"], totals["unpriced_calls"]), (1, 0))
            self.assertAlmostEqual(totals["cost_usd"], cost)
        # Live OpenRouter usage.cost takes precedence over built-in default rate estimates.
        record_usage(self.db, 1, "or-live", role="planner", vendor="openrouter",
                     model="qwen/qwen4-35b-a3b", input_tokens=1_000_000, cached_tokens=500_000,
                     output_tokens=1_000_000, provider_cost_usd=.042)
        live = session_usage(self.db, 1, "or-live")
        self.assertEqual((live["priced_calls"], live["unpriced_calls"]), (1, 0))
        self.assertAlmostEqual(live["cost_usd"], .042)
        record_usage(self.db, 1, "unknown", role="planner", vendor="openai", model="custom-unpriced-model",
                     input_tokens=1_000_000, cached_tokens=500_000, output_tokens=1_000_000)
        unknown = session_usage(self.db, 1, "unknown")
        self.assertEqual(
            (unknown["priced_calls"], unknown["unpriced_calls"], unknown["cost_usd"]), (0, 1, 0.0)
        )

    def test_retroactive_backfill_default_rates(self):
        now = time.time()
        rows = [
            (now, 1, "legacy", "planner", "openai", "gpt-6-luna",
             1_000_000, 500_000, 1_000_000, 0.0, None, 0, None),
            (now, 1, "legacy", "planner", "openai", "gpt-6-luna", 0, 0, 0, 0.0, None, 0, None),
            (now, 1, "legacy", "planner", "openai", "custom-unpriced-model",
             1_000_000, 0, 0, 0.0, None, 0, None),
            (now, 1, "legacy", "decision", "gemini", "gemini-helium", 1_000_000, 0, 0, 0.0, 9.0, 1, None),
            (now, 1, "other-legacy", "planner", "openai", "gpt-6-luna",
             1_000_000, 500_000, 1_000_000, 0.0, None, 0, None),
        ]
        for row in rows:
            self.db._exec(
                "INSERT INTO desktop_drive_usage(ts, owner_id, session_id, role, vendor, model,"
                " input_tokens, cached_tokens, output_tokens, audio_seconds, cost_usd, priced, base_cost_usd)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                row,
            )
        scoped = session_usage(self.db, 1, "legacy")
        self.assertEqual((scoped["priced_calls"], scoped["unpriced_calls"]), (2, 2))
        self.assertAlmostEqual(scoped["cost_usd"], .555 + 9.0)
        other_priced = [r["priced"] for r in self.db._exec(
            "SELECT priced FROM desktop_drive_usage WHERE session_id='other-legacy'"
        )]
        self.assertEqual(other_priced, [0])
        first = usage_summary(self.db, 1)
        backfill_default_rates(self.db, 1)
        self.assertEqual((first["totals"]["priced_calls"], first["totals"]["unpriced_calls"]), (3, 2))
        self.assertAlmostEqual(first["totals"]["cost_usd"], .555 + .555 + 9.0)
        # Removing a custom override falls back to the backfilled built-in default rate.
        save_rates(self.db, 1, RateTable(rates={"gemini:gemini-helium": {"input_per_1m": 9}}))
        save_rates(self.db, 1, RateTable(rates={}))
        after = usage_summary(self.db, 1)
        self.assertAlmostEqual(after["totals"]["cost_usd"], .555 + .555 + 1.50)


class CaptureTests(unittest.IsolatedAsyncioTestCase):
    async def test_decision_and_usage_shapes(self):
        callback = Mock()
        response = {"answers": {"step_done": True}, "usage": {
            "input_tokens": 25, "output_tokens": 2, "input_tokens_details": {"cached_tokens": 7}}}
        client = AsyncMock()
        client.post.return_value = httpx.Response(200, json=response)
        with patch("partyline.desktop_drive_decisions.key_for", return_value="key"):
            await ask_decisions(client, "openai:gpt-6-luna", "prompt", b"", (STEP_DONE_QUESTION,),
                                on_usage=callback)
        callback.assert_called_once_with(role="decision", vendor="openai", model="gpt-6-luna",
                                         input_tokens=25, cached_tokens=7, output_tokens=2)
        self.assertEqual(extract_provider_usage("gemini", {"usageMetadata": {
            "promptTokenCount": 7, "cachedContentTokenCount": 2, "candidatesTokenCount": 1,
            "thoughtsTokenCount": 3}}), dict(input_tokens=7, cached_tokens=2, output_tokens=4))
        self.assertEqual(extract_provider_usage("openrouter", {"usage": {
            "prompt_tokens": 7, "completion_tokens": 1, "cost": .23}}),
            dict(input_tokens=7, output_tokens=1, provider_cost_usd=.23))

    async def test_stream_records_once(self):
        callback = Mock()
        session = Mock(record_usage=callback)
        events = [{"message": {"usage": {"input_tokens": 9, "cache_read_input_tokens": 2}}},
                  {"usage": {"output_tokens": 1}}, {"usage": {"output_tokens": 5}}]
        data = "".join("data: " + json.dumps(e) + "\n\n" for e in events)
        transport = httpx.MockTransport(lambda request: httpx.Response(200, text=data))
        settings = DriveSettings(planner_model="anthropic:claude-sonnet-4-5")
        with patch("partyline.desktop_drive_providers.key_for", return_value="key"):
            async with httpx.AsyncClient(transport=transport) as client:
                hook = usage_hook(session, settings)
                async for _ in stream_plan(client, settings, "prompt", b"", on_usage=hook):
                    pass
        callback.assert_called_once_with(role="planner", vendor="anthropic", model="claude-sonnet-4-5",
                                         input_tokens=11, cached_tokens=2, output_tokens=5,
                                         provider_cost_usd=None)

    async def test_realtime_and_batch_audio(self):
        for key in (LOCAL_NEMOTRON_MODEL, "openai:gpt-4o-transcribe"):
            callback = Mock()
            settings = DriveSettings(realtime_stt_model=key)
            stream = RealtimeTranscriptionStream(settings, on_partial=AsyncMock(), on_final=AsyncMock(),
                                                 on_usage=callback)
            stream.ws = AsyncMock()
            await stream.send_audio(bytes(64000), 16000, 2)
            await stream._handle_event({"type": "transcription.done", "text": "hello",
                                        "usage": {"input_tokens": 3, "output_tokens": 1}})
            self.assertEqual(callback.call_args.kwargs["audio_seconds"], 1.)
            self.assertEqual(callback.call_args.kwargs["input_tokens"], 3)
            await stream.send_audio(bytes(16000), 16000, 1)
            await stream.close()
            self.assertEqual(callback.call_count, 2)
            self.assertEqual(callback.call_args.kwargs["audio_seconds"], .5)
        data = io.BytesIO()
        with wave.open(data, "wb") as wav:
            wav.setparams((2, 2, 16000, 0, "NONE", ""))
            wav.writeframes(bytes(64000))
        callback = Mock()
        with patch("partyline.desktop_drive_stt.shared_registry") as registry:
            backend = registry.return_value.get.return_value
            backend.status.return_value = {"available": True, "model": "small"}
            backend.transcribe.return_value = SimpleNamespace(text="hello")
            await transcribe(None, data.getvalue(), on_usage=callback)
        callback.assert_called_once_with(role="stt", vendor="local", model="small", audio_seconds=1.)

    async def test_batch_webm_uses_recognizer_seconds(self):
        callback = Mock()
        with patch("partyline.desktop_drive_stt.shared_registry") as registry, \
                patch("partyline.asr_backends.urllib.request.urlopen") as send:
            backend = OpenAICompatible("https://api.openai.com", "gpt-transcribe")
            registry.return_value.get.return_value = backend
            send.return_value.__enter__.return_value.read.return_value = (
                b'{"text":"hello","usage":{"type":"duration","seconds":10}}')
            await transcribe(None, b"compressed", "audio/webm", on_usage=callback)
        callback.assert_called_once_with(role="stt", vendor="openai", model="gpt-transcribe",
                                         audio_seconds=10.)

    async def test_realtime_partial_completion_keeps_audio_for_close(self):
        for commit in ("duration", "manual", "manual-vad"):
            callback = Mock()
            settings = DriveSettings(realtime_stt_model="openai:gpt-4o-transcribe")
            stream = RealtimeTranscriptionStream(settings, on_partial=AsyncMock(), on_final=AsyncMock(),
                                                 on_usage=callback)
            stream.ws = AsyncMock()
            await stream.send_audio(bytes(48000), 24000, 1, final=commit != "duration")
            await stream.send_audio(bytes(96000), 24000, 1)
            if commit == "manual-vad":
                await stream._handle_event({"type": "input_audio_buffer.speech_stopped", "item_id": "a",
                                            "audio_end_ms": 1000})
            usage = {"seconds": 1} if commit == "duration" else {"output_tokens": 4}
            await stream._handle_event({"type": "conversation.item.input_audio_transcription.completed",
                                        "item_id": "a", "usage": usage})
            await stream.close()
            self.assertEqual([call.kwargs["audio_seconds"] for call in callback.call_args_list], [1., 2.])
            self.assertNotIn("output_tokens", callback.call_args.kwargs)

    async def test_realtime_vad_completions_can_arrive_out_of_order(self):
        callback = Mock()
        settings = DriveSettings(realtime_stt_model="openai:gpt-4o-transcribe")
        stream = RealtimeTranscriptionStream(settings, on_partial=AsyncMock(), on_final=AsyncMock(),
                                             on_usage=callback)
        stream.ws = AsyncMock()
        await stream.send_audio(bytes(144000), 24000, 1)
        for item, end in (("a", 1000), ("b", 3000)):
            await stream._handle_event({"type": "input_audio_buffer.speech_stopped", "item_id": item,
                                        "audio_end_ms": end})
            await stream._handle_event({"type": "input_audio_buffer.committed", "item_id": item})
        for item, tokens in (("b", 20), ("a", 10)):
            await stream._handle_event({"type": "conversation.item.input_audio_transcription.completed",
                                        "item_id": item, "usage": {"input_tokens": tokens}})
        await stream.close()
        self.assertEqual([(c.kwargs["audio_seconds"], c.kwargs["input_tokens"])
                          for c in callback.call_args_list], [(2., 20), (1., 10)])

    async def test_delayed_vad_splits_manual_commit(self):
        for finish_second in (False, True):
            with self.subTest(finish_second=finish_second):
                callback = Mock()
                settings = DriveSettings(realtime_stt_model="openai:gpt-4o-transcribe")
                stream = RealtimeTranscriptionStream(settings, on_partial=AsyncMock(), on_final=AsyncMock(),
                                                     on_usage=callback)
                stream.ws = AsyncMock()
                await stream.send_audio(bytes(48000), 24000, 1)
                await stream.send_audio(bytes(96000), 24000, 1, final=True)
                await stream._handle_event({"type": "input_audio_buffer.speech_stopped", "item_id": "a",
                                            "audio_end_ms": 1000})
                for item in ("a", "b"):
                    await stream._handle_event({"type": "input_audio_buffer.committed", "item_id": item})
                done = "conversation.item.input_audio_transcription.completed"
                await stream._handle_event({"type": done, "item_id": "a", "usage": {"seconds": 1}})
                if finish_second:
                    await stream._handle_event({"type": done, "item_id": "b", "usage": {"output_tokens": 2}})
                await stream.close()
                self.assertEqual([c.kwargs["audio_seconds"] for c in callback.call_args_list], [1., 2.])
                self.assertEqual(callback.call_args.kwargs.get("output_tokens"), 2 if finish_second else None)

    async def test_multiple_delayed_stops_preserve_other_manual_commits(self):
        callback = Mock()
        settings = DriveSettings(realtime_stt_model="openai:gpt-4o-transcribe")
        stream = RealtimeTranscriptionStream(settings, on_partial=AsyncMock(), on_final=AsyncMock(),
                                             on_usage=callback)
        stream.ws = AsyncMock()
        for seconds in (2, 8, 4):
            await stream.send_audio(bytes(seconds * 48000), 24000, 1, final=True)
        for item, end in (("a", 3000), ("b", 6000)):
            await stream._handle_event({"type": "input_audio_buffer.speech_stopped", "item_id": item,
                                        "audio_end_ms": end})
        for item in ("first", "a", "b", "suffix", "last"):
            await stream._handle_event({"type": "input_audio_buffer.committed", "item_id": item})
            await stream._handle_event({"type": "transcription.done", "item_id": item})
        await stream.close()
        self.assertEqual([c.kwargs["audio_seconds"] for c in callback.call_args_list], [2., 1., 3., 4., 4.])

    async def test_local_dead_air_reset_skips_phantom_stt_usage_row(self):
        callback = Mock()
        settings = DriveSettings(realtime_stt_model=LOCAL_NEMOTRON_MODEL)
        stream = RealtimeTranscriptionStream(
            settings, on_partial=AsyncMock(), on_final=AsyncMock(), on_usage=callback,
            max_idle_audio_s=0.40,
        )
        stream.ws = AsyncMock()
        stream._generation_open = True
        # 5 * 80 ms silent chunks (0.40 s) trigger a local dead-air reset.
        silent = bytes(1280 * 2)
        for _ in range(5):
            await stream.send_audio(silent, 16000, 1)
        if stream.commit_task is not None:
            await asyncio.wait_for(stream.commit_task, 2.0)
        # Empty transcription.done (even with usage counters) must NOT emit a phantom stt row.
        await stream._handle_event({"type": "transcription.done", "text": "",
                                    "usage": {"input_tokens": 10, "output_tokens": 0}})
        self.assertEqual(callback.call_count, 0)
        # Closing after a silent dead-air reset also emits nothing.
        await stream.close()
        self.assertEqual(callback.call_count, 0)

        # Pre-DONE usage counters followed by disconnect before DONE must NOT emit a phantom stt row.
        callback_dc = Mock()
        stream_dc = RealtimeTranscriptionStream(
            settings, on_partial=AsyncMock(), on_final=AsyncMock(), on_usage=callback_dc,
            max_idle_audio_s=0.40,
        )
        stream_dc.ws = AsyncMock()
        stream_dc._generation_open = True
        for _ in range(5):
            await stream_dc.send_audio(silent, 16000, 1)
        if stream_dc.commit_task is not None:
            await asyncio.wait_for(stream_dc.commit_task, 2.0)
        await stream_dc._handle_event({"type": "transcription.usage", "item_id": "reset-1",
                                       "usage": {"input_tokens": 12}})
        await stream_dc._handle_event({"type": "transcription.usage",
                                       "usage": {"output_tokens": 2}})
        await stream_dc.close()
        self.assertEqual(callback_dc.call_count, 0)

        # If a dead-air flush unexpectedly yields non-empty final speech (even with an item commit ACK
        # and pre-DONE usage counters), it emits ONE combined row and close() emits nothing extra.
        callback2 = Mock()
        stream2 = RealtimeTranscriptionStream(
            settings, on_partial=AsyncMock(), on_final=AsyncMock(), on_usage=callback2,
            max_idle_audio_s=0.40,
        )
        stream2.ws = AsyncMock()
        stream2._generation_open = True
        for _ in range(5):
            await stream2.send_audio(silent, 16000, 1)
        if stream2.commit_task is not None:
            await asyncio.wait_for(stream2.commit_task, 2.0)
        await stream2._handle_event({"type": "input_audio_buffer.committed", "item_id": "item-rec"})
        await stream2._handle_event({"type": "transcription.usage", "item_id": "item-rec",
                                     "usage": {"input_tokens": 7}})
        await stream2._handle_event({"type": "transcription.done", "item_id": "item-rec",
                                     "text": "quiet speech"})
        await stream2.close()
        self.assertEqual(callback2.call_count, 1)
        self.assertAlmostEqual(callback2.call_args.kwargs["audio_seconds"], 0.40, places=6)
        self.assertEqual(callback2.call_args.kwargs["input_tokens"], 7)
