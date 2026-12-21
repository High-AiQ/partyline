import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx

from partyline.desktop_drive_providers import stream_plan
from partyline.desktop_drive_settings import DriveSettings
from partyline.desktop_drive_stt import transcribe
from partyline.transcriber import TranscribeSettings, Transcriber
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
        self.assertIn("openai", response.json()["providers"])
        self.assertIn("gemini", response.json()["providers"])
        self.assertIn("gpu_available", response.json())
        self.assertIn("local:medium", [item["model"] for item in response.json()["stt_options"]])
        values = {"planner_model": "openai-compatible:local", "planner_base_url": "https://example.test/v1",
                  "stt_model": "local:base"}
        self.assertEqual(self.client.put(PATH, json=values).status_code, 200)
        for key, value in values.items():
            self.assertEqual(self.client.get(PATH).json()[key], value)
        self.assertNotEqual(self.client.get(PATH, headers=self.other).json()["planner_model"],
                            values["planner_model"])
        for invalid in ({"planner_model": "unrecognized:model"}, {"planner_base_url": "file:///tmp"},
                        {"planner_base_url": "https://user:pass@example.test"},
                        {"stt_model": "other:model"}, {"planner_model": "openai-compatible:model"}):
            self.assertEqual(self.client.put(PATH, json=invalid).status_code, 422)


class Providers(unittest.IsolatedAsyncioTestCase):
    async def test_override_shares_one_model_and_restores_default(self):
        model = Mock()
        model.transcribe.return_value = ([SimpleNamespace(start=0, end=1, text=" words ")],
                                         SimpleNamespace(duration=1, language="en"))
        factory = Mock(return_value=model)
        backend = Transcriber(TranscribeSettings(device="cpu", model="small"), factory=factory,
                              installed=lambda: True)
        self.addCleanup(backend._cancel_timer)
        with patch("partyline.desktop_drive_stt.shared_registry") as registry:
            registry.return_value.get.return_value = backend
            backend.transcribe(b"test")
            for _ in range(2):
                self.assertEqual(await transcribe(None, "local:medium", b"take"), "words")
            backend.transcribe(b"test")
        self.assertEqual([c.args[0] for c in factory.call_args_list], ["small", "medium", "small"])

    @patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"})
    async def test_hosted_speech(self):
        def respond(request):
            self.assertEqual(request.url.path, "/v1/audio/transcriptions")
            self.assertEqual(request.headers["authorization"], "Bearer test-key")
            self.assertIn(b"whisper-1", request.content)
            self.assertIn(b"audio take", request.content)
            return httpx.Response(200, json={"text": "hello"})

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch("httpx.AsyncClient", return_value=client):
            self.assertEqual(await transcribe(None, "openai:whisper-1", b"audio take"), "hello")

    @patch.dict(os.environ, {"OPENAI_API_KEY": "vendor-key", "ANTHROPIC_API_KEY": "anthropic-key",
                             "GEMINI_API_KEY": "gemini-key", "OPENROUTER_API_KEY": "router-key"})
    async def test_provider_streams(self):
        def respond(request):
            body = json.loads(request.content)
            self.assertIn("anBlZw==", json.dumps(body))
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
                result = [token async for token in stream_plan(client, settings, "prompt", b"jpeg")]
                self.assertEqual(result, ["hi"])
