import json
from unittest.mock import patch

from partyline.desktop_drive_decisions import DecisionAnswer
from partyline.desktop_drive_protocol import decode_binary
from partyline.desktop_drive_subgoal import VOICE, SubGoal
from tests.test_desktop_drive_engine import EngineTestCase, frame


class EngineOverlayPrecedenceTests(EngineTestCase):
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

        step = 0

        async def endless_move(*args):
            nonlocal step
            step += 1
            yield f"move {step % 2 * 90} 0\n"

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

    async def test_agent_sub_goal_done_leaves_no_overlay(self):
        agent = SubGoal(controls=True, skip_step_eval=True)
        note = 'overlay {"text": "Look here"}\n'
        for goal, lines, shown in (
                (agent, 'click 10 20\ndone "Table is open."\n', []),
                (agent, "The table is open.\n", []),
                (agent, note + 'done "Table is open."\n', ["Look here"]),
                (VOICE, 'click 10 20\ndone "Table is open."\n', ["Table is open."]),
                (VOICE, "The table is open.\n", ["The table is open."])):
            self.sent.clear()
            self.session.active_overlay = None

            async def plan(*args, lines=lines, **options):
                yield lines

            with patch("partyline.desktop_drive_loop.stream_plan", plan):
                res = await self.session.run(text="open the table", goal=goal)
            self.assertTrue(res.ok, res.summary)
            self.assertIn("able is open.", res.summary)
            self.assertEqual([m["text"] for m in self.sent if m["type"] == "drive_overlay"], shown)
            self.assertEqual((self.session.active_overlay or {}).get("text"), shown[-1] if shown else None)
