import asyncio
import io
import json
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
from PIL import Image

from partyline.asr_presets import Broken
from partyline.desktop_drive_decisions import (
    DecisionAnswer,
    DecisionError,
    DecisionQuestion,
    ask_decisions,
    evaluate_step,
)
from partyline.desktop_drive_providers import stream_plan
from partyline.desktop_drive_settings import (
    DECIDERS,
    DEFAULT_LOCAL_NEMOTRON_URL,
    DEFAULT_LOCAL_PLANNER_URL,
    LEGACY_MOTOR_VLM_MODEL,
    LIVE_MULTIMODAL_MODELS,
    LOCAL_NEMOTRON_MODEL,
    LOCAL_PLANNER_VLM_8B_MODEL,
    LOCAL_REALTIME_DEFAULTS,
    MOTOR_MODELS,
    PLANNERS,
    REALTIME_STTS,
    DriveSettings,
    is_live_multimodal_model,
    local_realtime_targets,
    realtime_stt_configured,
    realtime_stt_streaming_enabled,
)
from partyline.desktop_drive_stt import transcribe
from tests.test_desktop_drive_routes import DesktopFixture

PATH = "/api/settings/desktop-drive"


class Settings(DesktopFixture):
    @patch.dict(os.environ, {"OPENAI_API_KEY": "test-key", "GOOGLE_API_KEY": "other-key"})
    def test_settings(self):
        for method in (self.client.get, self.client.put):
            args = {"json": {}} if method == self.client.put else {}
            self.assertEqual(method(PATH, headers=self.agent, **args).status_code, 403)
        response = self.client.get(PATH)
        self.assertNotIn("test-key", response.text)
        self.assertNotIn("other-key", response.text)
        body = response.json()
        self.assertEqual(body["planner_model"], "openai:gpt-6-luna")
        self.assertEqual(body["decision_model"], "openai:gpt-6-luna")
        self.assertIn("openai", body["providers"])
        self.assertIn("gemini", body["providers"])
        self.assertIn("openai:gpt-6.3-astra", body["available_planners"])
        self.assertIn("gemini:gemini-helium", body["available_planners"])
        self.assertEqual([item["model"] for item in body["decision_options"]], list(DECIDERS))
        self.assertEqual(body["realtime_stt_model"], "off")
        self.assertIsNone(body["realtime_stt_base_url"])
        self.assertEqual(body["realtime_stt_providers"], ["openai", "gemini"])
        self.assertEqual([item["model"] for item in body["realtime_stt_options"]], list(REALTIME_STTS))
        self.assertIn("voice_preset", body)
        self.assertIn("name", body["voice_preset"])
        values = {
            "planner_model": "openai-compatible:local",
            "planner_base_url": "https://example.test/v1",
            "decision_model": "openai-compatible:fast-judge",
            "decision_base_url": "https://decisions.example.test/v1",
            "realtime_stt_model": LOCAL_NEMOTRON_MODEL,
            "realtime_stt_base_url": "ws://127.0.0.1:8124",
        }
        self.assertEqual(self.client.put(PATH, json=values).status_code, 200)
        for key, value in values.items():
            self.assertEqual(self.client.get(PATH).json()[key], value)
        # The local Nemotron preset defaults cleanly to :8124 when the base URL is omitted.
        self.assertTrue(realtime_stt_configured(DriveSettings.load(self.db, 1)))

        nem_resp = self.client.put(PATH, json={"realtime_stt_model": LOCAL_NEMOTRON_MODEL})
        self.assertEqual(nem_resp.status_code, 200)
        self.assertEqual(nem_resp.json()["realtime_stt_base_url"], DEFAULT_LOCAL_NEMOTRON_URL)
        self.assertEqual(nem_resp.json()["realtime_stt_state"]["state"], "not_loaded")
        self.assertIn(LOCAL_PLANNER_VLM_8B_MODEL, nem_resp.json()["realtime_stt_states"])
        self.assertTrue(nem_resp.json()["realtime_stt_streaming"])
        self.assertEqual(nem_resp.json()["motor_model"], "same")
        self.assertNotIn(LEGACY_MOTOR_VLM_MODEL, MOTOR_MODELS)
        self.assertEqual([item["model"] for item in nem_resp.json()["motor_options"]], list(MOTOR_MODELS))

        status_resp = self.client.get("/api/desktop/status").json()
        self.assertEqual(status_resp["realtime_stt_state"]["state"], "not_loaded")
        self.assertIn(LOCAL_NEMOTRON_MODEL, status_resp["realtime_stt_states"])
        self.assertIn(LOCAL_PLANNER_VLM_8B_MODEL, status_resp["realtime_stt_states"])
        self.assertNotEqual(self.client.get(PATH, headers=self.other).json()["planner_model"],
                            values["planner_model"])
        for invalid in (
            {"planner_model": "unrecognized:model"},
            {"planner_base_url": "file:///tmp"},
            {"planner_base_url": "https://user:pass@example.test"},
            {"planner_model": "openai-compatible:model"},
            {"decision_model": "unrecognized:model"},
            {"decision_model": "openai-compatible:local"},
            {"decision_base_url": "https://user:pass@decisions.example.test"},
            {"realtime_stt_model": "anthropic:claude"},
            {"realtime_stt_model": "openai-compatible:custom-asr"},
            {"realtime_stt_base_url": "ws://user:pass@127.0.0.1:8123"},
            {"realtime_stt_base_url": "http://127.0.0.1:8123?token=bad"},
            {"unexpected_field": "nope"},
        ):
            self.assertEqual(self.client.put(PATH, json=invalid).status_code, 422)

    def test_legacy_saved_settings_with_stt_and_without_decision_loads_cleanly(self):
        legacy = json.dumps({
            "planner_model": "openai:gpt-5.4-mini",
            "planner_base_url": None,
            "stt_model": "local:small",
        })
        self.db.set_setting("desktop_drive:1", legacy)
        with patch.dict(os.environ, {}, clear=True):
            loaded = DriveSettings.load(self.db, 1)
            self.assertEqual(loaded.planner_model, "openai:gpt-5.4-mini")
            self.assertEqual(loaded.decision_model, "local")
            self.assertIsNone(loaded.decision_base_url)
            self.assertEqual(loaded.realtime_stt_model, "off")
            self.assertIsNone(loaded.realtime_stt_base_url)
            self.assertFalse(realtime_stt_configured(loaded))
            listing = loaded.listing(self.db)
            self.assertEqual(listing["realtime_stt_providers"], [])
            rt_avail = {item["model"]: item["available"] for item in listing["realtime_stt_options"]}
            self.assertTrue(rt_avail["off"])
            self.assertFalse(rt_avail["openai:gpt-4o-transcribe"])
            self.assertTrue(rt_avail[LOCAL_NEMOTRON_MODEL])
            avail = {item["model"]: item["available"] for item in listing["decision_options"]}
            self.assertFalse(avail["openai:gpt-6-luna"])
            self.assertFalse(avail["gemini:gemini-decision-2"])
            self.assertTrue(avail["openai-compatible:local"])
            self.assertTrue(avail["local"])
        with patch.dict(os.environ, {"OPENAI_API_KEY": "k"}, clear=True):
            self.assertEqual(DriveSettings.load(self.db, 1).decision_model, "openai:gpt-6-luna")
        with patch.dict(os.environ, {"GEMINI_API_KEY": "g"}, clear=True):
            self.assertEqual(DriveSettings.load(self.db, 1).decision_model, "gemini:gemini-decision-2")

    def test_planner_presets_match_latest_catalog(self):
        self.assertEqual(PLANNERS[0], "openai:gpt-6-luna")
        self.assertIn("openai:gpt-6.1-terra", PLANNERS)
        for expected in (
            "openai:gpt-6-luna", "openai:gpt-6.1-terra", "openai:gpt-6.2-sol", "openai:gpt-6.3-astra",
            "anthropic:claude-haiku-5-5", "anthropic:claude-sonnet-5-5",
            "anthropic:claude-opus-5-5", "anthropic:claude-fable-5-2",
            "gemini:gemini-4-hydrogen", "gemini:gemini-helium", "gemini:gemini-4-neon",
            "openrouter:qwen/qwen4-35b-a3b", "openrouter:deepseek/deepseek-v4.1-flash-1214",
            "openrouter:google/gemini-4-hydrogen",
            "openrouter:anthropic/claude-haiku-5.5", "openrouter:openai/gpt-6-luna",
            "openrouter:google/gemini-helium", LOCAL_PLANNER_VLM_8B_MODEL, "openai-compatible:local",
        ):
            self.assertIn(expected, PLANNERS)
        for excluded in ("gemini:gemini-3.8-flash", "gemini:gemini-3.5-flash-lite",
                         "gemini:gemini-4-carbon", "openrouter:google/gemini-3.8-flash",
                         LEGACY_MOTOR_VLM_MODEL):
            self.assertNotIn(excluded, PLANNERS)
        self.assertNotIn(LEGACY_MOTOR_VLM_MODEL, LOCAL_REALTIME_DEFAULTS)

    def test_live_multimodal_models_and_gemini_realtime_configuration(self):
        self.assertEqual(
            LIVE_MULTIMODAL_MODELS,
            ("openai:gpt-realtime-2.1", "gemini:gemini-live-1", "gemini:gemini-4-live"),
        )
        self.assertNotIn("gemini:gemini-live-duplex-1", LIVE_MULTIMODAL_MODELS)
        self.assertNotIn("gemini:gemini-live-duplex-1", REALTIME_STTS)
        # Saved/custom duplex stays recognized for routing to the live bridge's explicit error.
        self.assertTrue(is_live_multimodal_model("gemini:gemini-live-duplex-1"))
        for live_model in LIVE_MULTIMODAL_MODELS:
            self.assertIn(live_model, REALTIME_STTS)
            self.assertTrue(is_live_multimodal_model(live_model))
        for non_live in ("off", "openai:gpt-4o-transcribe", "openai:gpt-transcribe",
                         LOCAL_NEMOTRON_MODEL, "gemini:gemini-helium", "openai:gpt-6.1-terra"):
            self.assertFalse(is_live_multimodal_model(non_live))

        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(realtime_stt_configured(
                DriveSettings(realtime_stt_model="gemini:gemini-4-live")))
            self.assertFalse(realtime_stt_configured(
                DriveSettings(realtime_stt_model="openai:gpt-realtime-2.1")))
            empty_avail = {item["model"]: item["available"]
                           for item in DriveSettings().listing(self.db)["realtime_stt_options"]}
            for live_model in LIVE_MULTIMODAL_MODELS:
                self.assertFalse(empty_avail[live_model])
        with patch.dict(os.environ, {"GEMINI_API_KEY": "gm-k"}, clear=True):
            gem = DriveSettings(realtime_stt_model="gemini:gemini-4-live")
            self.assertTrue(realtime_stt_configured(gem))
            listing = gem.listing(self.db)
            self.assertEqual(listing["realtime_stt_providers"], ["gemini"])
            rt_avail = {item["model"]: item["available"] for item in listing["realtime_stt_options"]}
            self.assertTrue(rt_avail["gemini:gemini-live-1"])
            self.assertTrue(rt_avail["gemini:gemini-4-live"])
            self.assertFalse(rt_avail["openai:gpt-realtime-2.1"])
        with patch.dict(os.environ, {"OPENAI_API_KEY": "oa-k"}, clear=True):
            oa = DriveSettings(realtime_stt_model="openai:gpt-realtime-2.1")
            self.assertTrue(realtime_stt_configured(oa))
            self.assertFalse(realtime_stt_configured(
                DriveSettings(realtime_stt_model="gemini:gemini-live-1")))
            oa_avail = {item["model"]: item["available"]
                        for item in oa.listing(self.db)["realtime_stt_options"]}
            self.assertTrue(oa_avail["openai:gpt-realtime-2.1"])
            self.assertTrue(oa_avail["openai:gpt-4o-transcribe"])
            self.assertFalse(oa_avail["gemini:gemini-4-live"])
        with patch.dict(os.environ, {"GOOGLE_API_KEY": "g-k"}, clear=True):
            resp = self.client.put(PATH, json={"realtime_stt_model": "gemini:gemini-live-1"})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["realtime_stt_model"], "gemini:gemini-live-1")


class Providers(unittest.IsolatedAsyncioTestCase):
    async def test_transcribe_uses_default_voice_preset_and_refuses_unavailable(self):
        backend = Mock()
        backend.status.return_value = {"available": True, "model": "gpt-transcribe"}
        backend.transcribe.return_value = SimpleNamespace(text="  click submit  ")
        with patch("partyline.desktop_drive_stt.shared_registry") as registry:
            registry.return_value.get.return_value = backend
            self.assertEqual(await transcribe(None, b"audio-wav"), "click submit")
            registry.return_value.get.assert_called_once_with(None)
            backend.transcribe.assert_called_once_with(b"audio-wav", "audio/wav")
            for mime in ("audio/ogg", "audio/webm;codecs=opus"):
                with self.subTest(mime=mime):
                    self.assertEqual(await transcribe(None, b"take", mime=mime), "click submit")
                    backend.transcribe.assert_called_with(b"take", mime)

        broken = Broken("openai-compatible", "missing API key")
        with patch("partyline.desktop_drive_stt.shared_registry") as registry:
            registry.return_value.get.return_value = broken
            with self.assertRaises(ValueError):
                await transcribe(None, b"audio-wav")

    @patch.dict(os.environ, {"OPENAI_API_KEY": "vendor-key", "ANTHROPIC_API_KEY": "anthropic-key",
                             "GEMINI_API_KEY": "gemini-key", "OPENROUTER_API_KEY": "router-key"})
    async def test_provider_streams(self):
        def respond(request):
            body = json.loads(request.content)
            self.assertIn("anBlZw==", json.dumps(body))
            if request.url.host == "api.openai.com":
                self.assertEqual(request.url.path, "/v1/responses")
                self.assertEqual(request.headers["authorization"], "Bearer vendor-key")
                self.assertTrue(body["stream"])
                self.assertIs(body["store"], False)
                self.assertEqual(body["max_output_tokens"], 1024)
                self.assertEqual(body["input"][0]["role"], "system")
                self.assertEqual(body["input"][0]["content"][0]["type"], "input_text")
                self.assertEqual(body["input"][1]["content"][1]["image_url"],
                                 "data:image/jpeg;base64,anBlZw==")
                sse = (
                    'event: response.created\ndata: {"type":"response.created"}\n\n'
                    'event: response.output_text.delta\n'
                    'data: {"type":"response.output_text.delta","delta":"h"}\n\n'
                    'event: response.output_text.delta\n'
                    'data: {"type":"response.output_text.delta","delta":"i"}\n\n'
                    'event: response.completed\ndata: {"type":"response.completed"}\n\n'
                    'event: response.output_text.delta\n'
                    'data: {"type":"response.output_text.delta","delta":"ignored"}\n\n'
                )
                return httpx.Response(200, text=sse)
            if "x-goog-api-key" in request.headers:
                event = {"candidates": [{"content": {"parts": [{"text": "hi"}]}}]}
            elif "x-api-key" in request.headers:
                event = {"delta": {"text": "hi"}}
            else:
                if request.url.host == "example.test":
                    self.assertNotEqual(request.headers.get("authorization"), "Bearer vendor-key")
                self.assertTrue(body["stream"])
                event = {"choices": [{"delta": {"content": "hi"}}]}
            return httpx.Response(200, text=f"event: message\ndata: {json.dumps(event)}\n\ndata: [DONE]\n")

        for vendor in ("openai", "anthropic", "gemini", "openrouter", "openai-compatible"):
            settings = DriveSettings(planner_model=vendor + ":model",
                                     planner_base_url="https://example.test/v1")
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                result = "".join([token async for token in stream_plan(client, settings, "prompt", b"jpeg")])
                self.assertEqual(result, "hi")

    @patch.dict(os.environ, {"OPENAI_API_KEY": "vendor-key"})
    async def test_openai_responses_error_and_truncated_events(self):
        for event_type in ("error", "response.failed", "response.incomplete", "response.refusal.done"):
            sse = f'event: {event_type}\ndata: {json.dumps({"type": event_type})}\n\n'
            transport = httpx.MockTransport(lambda _req, text=sse: httpx.Response(200, text=text))
            settings = DriveSettings(planner_model="openai:gpt-6-luna")
            async with httpx.AsyncClient(transport=transport) as client:
                with self.assertRaises(ValueError):
                    _ = [t async for t in stream_plan(client, settings, "prompt", b"jpeg")]

        truncated = (
            'event: response.output_text.delta\n'
            'data: {"type":"response.output_text.delta","delta":"click 1 2"}\n\n'
        )
        transport = httpx.MockTransport(lambda _req: httpx.Response(200, text=truncated))
        async with httpx.AsyncClient(transport=transport) as client:
            with self.assertRaises(ValueError):
                _ = [t async for t in stream_plan(client, DriveSettings(planner_model="openai:gpt-6-luna"),
                                                  "prompt", b"jpeg")]


class Decisions(unittest.IsolatedAsyncioTestCase):
    QUESTIONS = (
        DecisionQuestion(
            "step_done", "predicate", "Did the step finish?",
            true_description="Goal is complete.", false_description="Goal is not complete.",
        ),
        DecisionQuestion(
            "next_mode", "choice", "Pick mode",
            choices=(("keep", "Keep queued actions"), ("replan", "Replan from scratch")),
        ),
        DecisionQuestion(
            "progress", "score", "Progress rubric",
            levels=(("low", "Not started"), ("mid", "In progress"), ("high", "Finished")),
        ),
    )

    @patch.dict(os.environ, {"OPENAI_API_KEY": "oa-secret-key"})
    async def test_openai_decisions_request_and_parsing(self):
        seen = {}

        def respond(request):
            seen["url"] = str(request.url)
            seen["auth"] = request.headers["authorization"]
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={
                "model": "gpt-6-luna",
                "answers": [
                    {"type": "predicate", "name": "step_done", "probability": 0.95},
                    {"type": "choice", "name": "next_mode", "choice": "keep", "confidence": 0.88},
                    {"type": "score", "name": "progress", "score": 2.85, "confidence": 0.92},
                ],
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            answers = await ask_decisions(client, "openai:gpt-6-luna", "goal", b"jpeg", self.QUESTIONS)
            verdict = await evaluate_step(
                client, DriveSettings(decision_model="openai:gpt-6-luna"),
                instruction="submit", actions=[], remaining=[], jpeg=b"jpeg", include_replan=False,
            )
        self.assertEqual(seen["url"], "https://api.openai.com/v1/decisions")
        self.assertEqual(seen["auth"], "Bearer oa-secret-key")
        self.assertEqual(seen["body"]["model"], "gpt-6-luna")
        self.assertEqual(seen["body"]["input"][0]["content"][1]["image_url"],
                         "data:image/jpeg;base64,anBlZw==")
        self.assertEqual(answers["step_done"], DecisionAnswer(True, 0.95))
        self.assertEqual(answers["next_mode"], DecisionAnswer("keep", 0.88))
        self.assertEqual(answers["progress"], DecisionAnswer(2.85, 0.92))
        self.assertTrue(verdict.step_done)

        # Verify request schema for choice objects and score levels on the first call.
        def capture(request):
            seen["full_questions"] = json.loads(request.content)["questions"]
            return httpx.Response(200, json={"answers": [
                {"type": "predicate", "name": "step_done", "probability": 0.12},
            ]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(capture)) as client:
            low = await ask_decisions(client, "openai:gpt-6-luna", "goal", b"jpeg", self.QUESTIONS)
        self.assertEqual(seen["full_questions"][1]["choices"], [
            {"value": "keep", "description": "Keep queued actions"},
            {"value": "replan", "description": "Replan from scratch"},
        ])
        self.assertEqual(seen["full_questions"][2]["levels"], [
            {"label": "low", "description": "Not started"},
            {"label": "mid", "description": "In progress"},
            {"label": "high", "description": "Finished"},
        ])
        self.assertEqual(low["step_done"], DecisionAnswer(False, 0.88))

        # Reject NaN, infinite, and out-of-range probabilities/confidences cleanly.
        for bad_json in (
            '{"answers":[{"type":"predicate","name":"step_done","probability":NaN}]}',
            '{"answers":[{"type":"predicate","name":"step_done","probability":Infinity}]}',
            '{"answers":[{"type":"predicate","name":"step_done","probability":1.5}]}',
            '{"answers":[{"type":"predicate","name":"step_done","probability":-0.1}]}',
        ):
            transport = httpx.MockTransport(
                lambda _req, text=bad_json: httpx.Response(200, text=text)
            )
            async with httpx.AsyncClient(transport=transport) as client:
                with self.assertRaises(DecisionError):
                    await ask_decisions(client, "openai:gpt-6-luna", "goal", b"jpeg", self.QUESTIONS[:1])
                verdict = await evaluate_step(
                    client, DriveSettings(decision_model="openai:gpt-6-luna"),
                    instruction="submit", actions=[], remaining=[], jpeg=b"jpeg", include_replan=False,
                )
                self.assertFalse(verdict.step_done)

    @patch.dict(os.environ, {"GEMINI_API_KEY": "gem-secret-key"})
    async def test_gemini_decisions_request_and_parsing(self):
        seen = {}

        def respond(request):
            seen["url"] = str(request.url)
            seen["key"] = request.headers["x-goog-api-key"]
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={
                "answers": {
                    "step_done": {"type": "noul", "noul": 0.99, "confidence": 0.98},
                    "next_mode": {"type": "choice", "choice": "replan", "confidence": 0.85},
                    "progress": {"type": "score", "score": 1.12, "confidence": 0.8},
                }
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            answers = await ask_decisions(client, "gemini:gemini-decision-2", "goal", b"jpeg",
                                          self.QUESTIONS)
            verdict = await evaluate_step(
                client, DriveSettings(decision_model="gemini:gemini-decision-2"),
                instruction="submit", actions=[], remaining=[], jpeg=b"jpeg", include_replan=False,
            )
        self.assertEqual(seen["url"], "https://generativelanguage.googleapis.com/v1beta/decisions")
        self.assertEqual(seen["key"], "gem-secret-key")
        self.assertEqual(seen["body"]["model"], "gemini-decision-2")
        self.assertEqual(seen["body"]["input"][1],
                         {"type": "image", "data": "anBlZw==", "mime_type": "image/jpeg"})
        self.assertEqual(answers["step_done"], DecisionAnswer(True, 0.98))
        self.assertEqual(answers["next_mode"], DecisionAnswer("replan", 0.85))
        self.assertEqual(answers["progress"], DecisionAnswer(1.12, 0.8))
        self.assertTrue(verdict.step_done)

        def capture(request):
            seen["full_questions"] = json.loads(request.content)["questions"]
            return httpx.Response(200, json={
                "answers": {"step_done": {"type": "noul", "noul": 0.03, "confidence": 0.97}}
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(capture)) as client:
            neg = await ask_decisions(client, "gemini:gemini-decision-2", "goal", b"jpeg", self.QUESTIONS)
        self.assertEqual(seen["full_questions"]["step_done"]["criteria"], {
            "true_description": "Goal is complete.", "false_description": "Goal is not complete.",
        })
        self.assertEqual(seen["full_questions"]["next_mode"]["criteria"], {
            "keep": "Keep queued actions", "replan": "Replan from scratch",
        })
        self.assertEqual(seen["full_questions"]["progress"]["criteria"],
                         ["Not started", "In progress", "Finished"])
        self.assertEqual(neg["step_done"], DecisionAnswer(False, 0.97))

    @patch.dict(os.environ, {"OPENAI_API_KEY": "oa-key", "ANTHROPIC_API_KEY": "an-key",
                             "GEMINI_API_KEY": "gm-key", "OPENROUTER_API_KEY": "or-key"})
    async def test_third_party_and_local_structured_json_decisions(self):
        payload = json.dumps({"answers": {"step_done": {"value": True, "confidence": 0.93}}})
        seen_urls = []

        def respond(request):
            seen_urls.append(str(request.url))
            if request.url.host == "decisions.example.test":
                self.assertNotIn("authorization", request.headers)
                return httpx.Response(200, json={
                    "choices": [{"message": {"content": f"```json\n{payload}\n```"}}]
                })
            if request.url.host == "api.openai.com":
                return httpx.Response(200, json={"output_text": payload})
            if request.url.host == "api.anthropic.com":
                return httpx.Response(200, json={"content": [{"type": "text", "text": payload}]})
            if request.url.host == "generativelanguage.googleapis.com":
                return httpx.Response(200, json={
                    "candidates": [{"content": {"parts": [{"text": payload}]}}]
                })
            return httpx.Response(200, json={"choices": [{"message": {"content": payload}}]})

        cases = (
            ("anthropic:claude-haiku-5-5", None, "https://api.anthropic.com/v1/messages"),
            ("openrouter:openai/gpt-6-luna", None, "https://openrouter.ai/api/v1/chat/completions"),
            ("openai-compatible:local", "https://decisions.example.test/v1",
             "https://decisions.example.test/v1/chat/completions"),
            ("openai:gpt-6.1-terra", None, "https://api.openai.com/v1/responses"),
            ("gemini:gemini-helium", None,
             "https://generativelanguage.googleapis.com/v1beta/models/gemini-helium:generateContent"),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            for model, base_url, expected_url in cases:
                ans = await ask_decisions(client, model, "goal", b"jpeg", self.QUESTIONS[:1],
                                          base_url=base_url)
                self.assertEqual(ans["step_done"], DecisionAnswer(True, 0.93))
                self.assertEqual(seen_urls[-1], expected_url)

    async def test_local_heuristics_and_fake_use_no_network(self):
        def boom(_request):
            raise AssertionError("network must not be called")

        def make_jpeg(rgb):
            buf = io.BytesIO()
            Image.new("RGB", (64, 36), rgb).save(buf, format="JPEG")
            return buf.getvalue()

        light = make_jpeg((245, 245, 245))
        slightly_changed = make_jpeg((235, 235, 235))
        dark = make_jpeg((15, 15, 15))

        async with httpx.AsyncClient(transport=httpx.MockTransport(boom)) as client:
            settings = DriveSettings(decision_model="local")
            # Major visual shift before queued pointer action triggers conservative replan.
            diverged = await evaluate_step(
                client, settings, instruction="open dialog",
                actions=[{"verb": "click", "args": {"x": 10, "y": 10}}],
                remaining=[{"verb": "click", "args": {"x": 30, "y": 30}}],
                jpeg=dark, prev_jpeg=light, include_replan=True,
            )
            self.assertFalse(diverged.step_done)
            self.assertTrue(diverged.replan)

            # Small UI change or non-pointer action continues normally.
            minor = await evaluate_step(
                client, settings, instruction="focus field",
                actions=[{"verb": "click", "args": {"x": 10, "y": 10}}],
                remaining=[{"verb": "click", "args": {"x": 30, "y": 30}}],
                jpeg=slightly_changed, prev_jpeg=light, include_replan=True,
            )
            self.assertFalse(minor.replan)
            self.assertFalse(minor.step_done)

            typing = await evaluate_step(
                client, settings, instruction="type text",
                actions=[{"verb": "click", "args": {"x": 10, "y": 10}}],
                remaining=[{"verb": "type", "args": {"text": "hello"}}],
                jpeg=dark, prev_jpeg=light, include_replan=True,
            )
            self.assertFalse(typing.replan)

            # Identical frame with repeated identical action triggers stuck-action replan.
            stuck = await evaluate_step(
                client, settings, instruction="click again",
                actions=[{"verb": "click", "args": {"x": 10, "y": 10}}],
                remaining=[{"verb": "click", "args": {"x": 10, "y": 10}}],
                jpeg=light, prev_jpeg=light, include_replan=True,
            )
            self.assertTrue(stuck.replan)
            self.assertFalse(stuck.step_done)

            # Unreadable / corrupt frame bytes (distinct or identical) are inconclusive.
            for prev_bad, next_bad in ((light, b"not-a-valid-jpeg"), (b"corrupt", b"corrupt")):
                corrupt = await evaluate_step(
                    client, settings, instruction="open dialog",
                    actions=[{"verb": "click", "args": {"x": 10, "y": 10}}],
                    remaining=[{"verb": "click", "args": {"x": 10, "y": 10}}],
                    jpeg=next_bad, prev_jpeg=prev_bad, include_replan=True,
                )
                self.assertFalse(corrupt.replan)
                self.assertFalse(corrupt.step_done)

            # Turn-boundary completion stays conservatively inconclusive (planner decides).
            boundary = await evaluate_step(
                client, settings, instruction="finish",
                actions=[{"verb": "click", "args": {"x": 10, "y": 10}}],
                remaining=[], jpeg=dark, prev_jpeg=light, include_replan=False,
            )
            self.assertFalse(boundary.step_done)
            self.assertFalse(boundary.replan)

            fake_done = await ask_decisions(client, "fake:done", "goal", light, self.QUESTIONS[:1])
            self.assertEqual(fake_done["step_done"], DecisionAnswer(True, 1.0))

    @patch.dict(os.environ, {"OPENAI_API_KEY": "super-secret-token"})
    async def test_decision_errors_and_timeouts_never_leak_secrets(self):
        def server_err(_request):
            return httpx.Response(500, text="internal secret dump super-secret-token")

        async with httpx.AsyncClient(transport=httpx.MockTransport(server_err)) as client:
            with self.assertRaises(DecisionError) as ctx:
                await ask_decisions(client, "openai:gpt-6-luna", "goal", b"jpeg", self.QUESTIONS[:1])
            self.assertNotIn("super-secret-token", str(ctx.exception))
            self.assertNotIn("internal secret dump", str(ctx.exception))

        def timeout_err(_request):
            raise httpx.ReadTimeout("timed out")

        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_err)) as client:
            with self.assertRaises(DecisionError) as ctx:
                await ask_decisions(client, "openai:gpt-6-luna", "goal", b"jpeg", self.QUESTIONS[:1],
                                    timeout=0.05)
            self.assertIn("timed out", str(ctx.exception))

        async def slow_respond(_request):
            await asyncio.sleep(1.0)
            return httpx.Response(200, json={"answers": []})

        started = time.monotonic()
        async with httpx.AsyncClient(transport=httpx.MockTransport(slow_respond)) as client:
            with self.assertRaises(DecisionError) as ctx:
                await ask_decisions(client, "openai:gpt-6-luna", "goal", b"jpeg", self.QUESTIONS[:1],
                                    timeout=0.05)
            self.assertIn("timed out", str(ctx.exception))
        self.assertLess(time.monotonic() - started, 0.5)

        with patch.dict(os.environ, {}, clear=True):
            async with httpx.AsyncClient(transport=httpx.MockTransport(server_err)) as client:
                with self.assertRaises(DecisionError):
                    await ask_decisions(client, "openai:gpt-6-luna", "goal", b"jpeg", self.QUESTIONS[:1])


class SpeechModeRouteTests(DesktopFixture):
    def test_changing_speech_mode_on_an_active_session_resets_its_audio_stream(self):
        closed = []

        async def close():
            closed.append(True)

        active = SimpleNamespace(
            owner=SimpleNamespace(user_id=1),  # The first person created owns the request.
            realtime_stt_model="off", realtime_stt_streaming=True, audio_stream=SimpleNamespace(close=close),
            view=dict)
        self.hub.drive.active = active
        self.assertEqual(self.client.put(PATH, json={"realtime_stt_model": "off"}).status_code, 200)
        self.assertEqual(closed, [])  # Nothing relevant changed.
        body = {"realtime_stt_model": LOCAL_NEMOTRON_MODEL, "realtime_stt_streaming": False}
        self.assertEqual(self.client.put(PATH, json=body).status_code, 200)
        self.assertEqual(closed, [True])
        self.assertEqual((active.realtime_stt_model, active.realtime_stt_streaming),
                         (LOCAL_NEMOTRON_MODEL, False))
        back = {**body, "realtime_stt_streaming": True}
        self.assertEqual(self.client.put(PATH, json=back).status_code, 200)
        self.assertEqual(closed, [True, True])
        self.assertTrue(active.realtime_stt_streaming)

    def test_rows_saved_with_a_bad_port_before_validation_still_load(self):
        for url in ("http://127.0.0.1:0", "http://127.0.0.1:65536"):
            self.db.set_setting("desktop_drive:1", json.dumps({
                "planner_model": "openai-compatible:local", "planner_base_url": url,
                "decision_model": "local", "motor_model": "openai-compatible:other", "motor_base_url": url}))
            self.assertEqual(self.client.get(PATH).status_code, 200)
            self.assertEqual(self.client.get("/api/desktop/status").status_code, 200)
            loaded = DriveSettings.load(self.db, 1)
            self.assertEqual((loaded.planner_model, loaded.motor_model), ("openai:gpt-6-luna", "same"))
            self.assertEqual((loaded.decision_model, loaded.motor_base_url), ("local", None))
        self.db.set_setting("desktop_drive:1", json.dumps({
            "planner_model": "openai:gpt-6-luna", "decision_model": "local", "realtime_stt_model": "off",
            "realtime_stt_base_url": "ws://127.0.0.1:0"}))
        loaded = DriveSettings.load(self.db, 1)
        self.assertEqual((loaded.planner_model, loaded.realtime_stt_base_url), ("openai:gpt-6-luna", None))

    def test_one_bad_legacy_pair_does_not_reset_unrelated_settings(self):
        self.db.set_setting("desktop_drive:1", json.dumps({
            "planner_model": "openai-compatible:local", "planner_base_url": "http://127.0.0.1:0",
            "decision_model": "local", "realtime_stt_model": LOCAL_NEMOTRON_MODEL,
            "realtime_stt_base_url": "http://127.0.0.1:8124", "realtime_stt_streaming": False,
            "motor_model": "openai-compatible:my-vlm", "motor_base_url": "http://127.0.0.1:9000"}))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}):
            got = self.client.get(PATH).json()
            self.assertEqual((got["planner_model"], got["decision_model"]), ("openai:gpt-6-luna", "local"))
            self.assertEqual((got["realtime_stt_model"], got["realtime_stt_streaming"]),
                             (LOCAL_NEMOTRON_MODEL, False))
            self.assertEqual(got["motor_model"], "openai-compatible:my-vlm")
            self.assertEqual(got["motor_base_url"], "http://127.0.0.1:9000")
            body = {key: got[key] for key in DriveSettings.model_fields}
            body.update(motor_model="same", motor_base_url=None)
            saved = self.client.put(PATH, json=body).json()
        self.assertEqual(
            (saved["decision_model"], saved["realtime_stt_model"]), ("local", LOCAL_NEMOTRON_MODEL))
        self.assertFalse(saved["realtime_stt_streaming"])

    def test_preset_named_planner_and_decision_models_recover_without_resetting_speech(self):
        for key, bad_model in (("planner", "openai-compatible:local"), ("decision", LOCAL_NEMOTRON_MODEL)):
            self.db.set_setting("desktop_drive:1", json.dumps({
                "planner_model": "openai:gpt-6-luna", "decision_model": "local",
                f"{key}_model": bad_model, f"{key}_base_url": "http://127.0.0.1:0",
                "realtime_stt_model": LOCAL_NEMOTRON_MODEL, "realtime_stt_streaming": False}))
            loaded = DriveSettings.load(self.db, 1)
            self.assertEqual((loaded.realtime_stt_model, loaded.realtime_stt_streaming),
                             (LOCAL_NEMOTRON_MODEL, False))
            self.assertNotEqual(getattr(loaded, f"{key}_model"), bad_model)

    def test_out_of_range_motor_port_is_a_422_and_never_persisted(self):
        bad = {"motor_model": "openai-compatible:local", "motor_base_url": "http://127.0.0.1:99999"}
        self.assertEqual(self.client.put(PATH, json=bad).status_code, 422)
        self.assertEqual(self.client.get(PATH).status_code, 200)
        self.assertEqual(self.client.get("/api/desktop/status").status_code, 200)
        self.assertEqual(self.client.get(PATH).json()["motor_model"], "same")

    def test_saved_legacy_motor_vlm_row_migrates_to_same_on_load(self):
        self.db.set_setting("desktop_drive:1", json.dumps({
            "planner_model": "openai:gpt-6-luna", "decision_model": "local",
            "motor_model": LEGACY_MOTOR_VLM_MODEL, "motor_base_url": "http://127.0.0.1:8125",
        }))
        loaded = DriveSettings.load(self.db, 1)
        self.assertEqual(loaded.motor_model, "same")
        self.assertIsNone(loaded.motor_base_url)
        got = self.client.get(PATH).json()
        self.assertEqual(got["motor_model"], "same")
        self.assertIsNone(got["motor_base_url"])
        self.assertIn(LOCAL_PLANNER_VLM_8B_MODEL, got["realtime_stt_states"])

    def test_local_planner_vlm_autofills_default_url_and_tracks_targets(self):
        resp = self.client.put(PATH, json={"planner_model": LOCAL_PLANNER_VLM_8B_MODEL})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["planner_base_url"], DEFAULT_LOCAL_PLANNER_URL)
        self.assertIn(LOCAL_PLANNER_VLM_8B_MODEL, body["available_planners"])
        self.assertIn(LOCAL_PLANNER_VLM_8B_MODEL, body["realtime_stt_states"])

        # Bad port on LOCAL_PLANNER_VLM_8B_MODEL recovers by auto-filling its default URL.
        self.db.set_setting("desktop_drive:1", json.dumps({
            "planner_model": LOCAL_PLANNER_VLM_8B_MODEL, "planner_base_url": "http://127.0.0.1:0",
            "decision_model": "local",
        }))
        recovered = DriveSettings.load(self.db, 1)
        self.assertEqual(recovered.planner_model, LOCAL_PLANNER_VLM_8B_MODEL)
        self.assertEqual(recovered.planner_base_url, DEFAULT_LOCAL_PLANNER_URL)

        # Custom openai-compatible planner appears in local_realtime_targets and /api/desktop/status.
        custom = self.client.put(PATH, json={
            "planner_model": "openai-compatible:custom-vlm",
            "planner_base_url": "http://127.0.0.1:9125",
        })
        self.assertEqual(custom.status_code, 200)
        targets = local_realtime_targets(DriveSettings.load(self.db, 1))
        self.assertEqual(targets["openai-compatible:custom-vlm"], "http://127.0.0.1:9125")
        self.assertIn("openai-compatible:custom-vlm",
                      self.client.get("/api/desktop/status").json()["realtime_stt_states"])

        # Motor Nemotron default and non-PLANNERS LOCAL_REALTIME_DEFAULTS entries still auto-fill.
        nem_motor = DriveSettings(decision_model="local", motor_model=LOCAL_NEMOTRON_MODEL)
        self.assertEqual(nem_motor.motor_base_url, DEFAULT_LOCAL_NEMOTRON_URL)
        with patch.dict("partyline.desktop_drive_settings.LOCAL_REALTIME_DEFAULTS",
                        {"openai-compatible:extra-vlm": "http://127.0.0.1:8126"}):
            extra = DriveSettings(decision_model="local", planner_model="openai-compatible:extra-vlm")
            self.assertEqual(extra.planner_base_url, "http://127.0.0.1:8126")


class SpeechModeAndMotorSettingsTests(unittest.TestCase):
    def test_saved_voxtral_settings_migrate_to_off(self):
        raw = ('{"realtime_stt_model": "openai-compatible:mistralai/Voxtral-Mini-4B-Realtime-2602",'
               ' "realtime_stt_base_url": "http://127.0.0.1:8123", "decision_model": "local"}')
        settings = DriveSettings.model_validate_json(raw)
        self.assertEqual(settings.realtime_stt_model, "off")
        self.assertIsNone(settings.realtime_stt_base_url)
        self.assertFalse(realtime_stt_configured(settings))

    def test_saved_legacy_qwen3_vl_motor_migrates_to_same(self):
        for raw in (
            json.dumps({"motor_model": LEGACY_MOTOR_VLM_MODEL, "motor_base_url": "http://127.0.0.1:8125",
                        "decision_model": "local"}),
            json.dumps({"motor_model": LEGACY_MOTOR_VLM_MODEL, "decision_model": "local"}),
        ):
            settings = DriveSettings.model_validate_json(raw)
            self.assertEqual(settings.motor_model, "same")
            self.assertIsNone(settings.motor_base_url)

    def test_streaming_defaults_on_and_needs_a_configured_model(self):
        self.assertTrue(DriveSettings(decision_model="local").realtime_stt_streaming)
        nemotron = DriveSettings(decision_model="local", realtime_stt_model=LOCAL_NEMOTRON_MODEL)
        self.assertTrue(realtime_stt_streaming_enabled(nemotron))
        batch = nemotron.model_copy(update={"realtime_stt_streaming": False})
        self.assertFalse(realtime_stt_streaming_enabled(batch))
        self.assertFalse(realtime_stt_streaming_enabled(DriveSettings(decision_model="local")))

    def test_motor_model_defaults_and_custom_compatible(self):
        settings = DriveSettings(decision_model="local")
        self.assertEqual((settings.planner_model, settings.motor_model), ("openai:gpt-6-luna", "same"))
        custom = DriveSettings(decision_model="local", motor_model="openai-compatible:my-vlm",
                               motor_base_url="http://127.0.0.1:9000")
        self.assertEqual(custom.motor_base_url, "http://127.0.0.1:9000")
        with self.assertRaises(ValueError):
            DriveSettings(decision_model="local", motor_model="openai-compatible:other")
        with self.assertRaises(ValueError):
            DriveSettings(decision_model="local", motor_model="unknown:model")
        with self.assertRaises(ValueError):
            DriveSettings(decision_model="local", motor_model="openai:gpt-6-luna",
                          motor_base_url="https://user:pass@example.test")

    def test_malformed_base_url_ports_are_rejected_before_saving(self):
        for key in ("motor_base_url", "realtime_stt_base_url", "planner_base_url"):
            for url in ("http://127.0.0.1:99999", "http://127.0.0.1:0", "http://127.0.0.1:abc"):
                with self.assertRaises(ValueError):
                    DriveSettings(decision_model="local", motor_model="openai:gpt-6-luna",
                                  realtime_stt_model="off", **{key: url})
