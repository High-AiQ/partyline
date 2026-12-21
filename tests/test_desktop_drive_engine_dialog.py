import asyncio
import json
from unittest.mock import patch

import httpx

from partyline.desktop_drive_protocol import decode_binary
from tests.test_desktop_drive_engine import EngineTestCase, packet


class EngineDialogTests(EngineTestCase):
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
