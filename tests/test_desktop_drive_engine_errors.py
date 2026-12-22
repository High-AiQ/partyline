import json
import os
from unittest.mock import patch

import httpx

from partyline.desktop_drive_protocol import decode_binary
from tests.test_desktop_drive_engine import EngineTestCase, frame


class EngineErrorAndOverlayTests(EngineTestCase):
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
        step = 0

        async def endless(*args):
            nonlocal step
            step += 1
            yield f"move {step % 2 * 90} 0\n"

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
