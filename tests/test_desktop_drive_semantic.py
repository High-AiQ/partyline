import unittest
from unittest.mock import AsyncMock, patch

from partyline.desktop_drive_semantic import (
    SemanticActionError, execute_click_element, execute_wait_for, match_elements, validate_semantic_step,
)


class SemanticTests(unittest.IsolatedAsyncioTestCase):
    def test_matching_and_validation(self):
        elements = [{"name": "Save as", "cx": 1, "cy": 2}, {"name": "Save", "cx": 2, "cy": 3},
                    {"name": "Save", "enabled": False, "cx": 3, "cy": 4}]
        self.assertEqual(match_elements(elements, name="save", clickable_only=True),
                         [elements[1], elements[0]])
        for name, args in [("click_element", {"name": " "}), ("wait_for", {}),
                           ("wait_for", {"text": "x", "timeout_ms": 1})]:
            with self.assertRaises(ValueError):
                validate_semantic_step(name, args, 100, 100)

    async def test_click_resolves_fresh_and_fails_closed(self):
        session = unittest.mock.Mock(device={"capabilities": ["drive_uia"]})
        session.hud = AsyncMock()
        session.command = AsyncMock()
        snapshots = [{"elements": [{"name": "Save", "cx": 10, "cy": 20}]},
                     {"elements": [{"name": "Save", "cx": 33, "cy": 20}]}]
        with patch("partyline.desktop_drive_semantic.request_uia", new=AsyncMock(side_effect=snapshots)):
            await execute_click_element(session, {"name": "Save"})
            await execute_click_element(session, {"name": "Save", "double": True})
        session.command.assert_awaited_with("double", {"x": 33, "y": 20, "button": "left"})
        with patch("partyline.desktop_drive_semantic.request_uia", new=AsyncMock(return_value={"elements": [
                {"name": "Save one", "cx": 1, "cy": 2}, {"name": "Save two", "cx": 3, "cy": 4}]})):
            with self.assertRaisesRegex(SemanticActionError, "Ambiguous.*Specify index or role"):
                await execute_click_element(session, {"name": "Save"})
        self.assertEqual(session.command.await_count, 2)

    async def test_wait_conditions(self):
        owner = object()
        session = unittest.mock.Mock(device={"capabilities": ["drive_uia"]}, owner=owner, stopped=False)
        uia = {"window": {"title": "Ready"}, "elements": [{"role": "Document", "value": "example.test"}]}
        with patch("partyline.desktop_drive_semantic.request_uia", new=AsyncMock(return_value=uia)):
            result = await execute_wait_for(session, {"text": "ready", "gone": "loading",
                                                      "url_contains": "example"})
        self.assertTrue(result["matched"])

    async def test_index_no_match_and_exact_priority(self):
        session = unittest.mock.Mock(device={"capabilities": ["drive_uia"]})
        session.hud, session.command = AsyncMock(), AsyncMock()
        elements = [{"name": "Open menu", "cx": 1, "cy": 2, "role": "Button"},
                    {"name": "Open", "cx": 3, "cy": 4, "role": "Button"}]
        request = AsyncMock(return_value={"elements": elements})
        with patch("partyline.desktop_drive_semantic.request_uia", new=request):
            self.assertEqual((await execute_click_element(session, {"name": "Open"}))["x"], 3)
            self.assertEqual((await execute_click_element(session, {"name": "Open", "index": 1}))["x"], 1)
            with self.assertRaisesRegex(SemanticActionError, "out of range"):
                await execute_click_element(session, {"name": "Open", "index": 2})
            with self.assertRaisesRegex(SemanticActionError, "No clickable"):
                await execute_click_element(session, {"name": "Missing"})

    async def test_find_filters_and_compact(self):
        from partyline.desktop_drive_semantic import FindIn, find_controls

        session = unittest.mock.Mock(device={"capabilities": ["drive_uia"]}, in_flight=0)
        elements = [{"name": "Open", "role": "Button", "cx": 1, "cy": 2},
                    {"name": "Open", "role": "Edit", "cx": 3, "cy": 4}]
        request = AsyncMock(return_value={"window": {}, "elements": elements})
        body = FindIn(query="open", role="button", exact=True, compact=True,
                      crop={"x": 5, "y": 5, "width": 10, "height": 10}, limit=1)
        with patch("partyline.desktop_drive_semantic.request_uia", new=request):
            result = await find_controls(session, body)
        self.assertEqual(result["total_matches"], 1)
        self.assertIsInstance(result["matches"][0], str)
        self.assertEqual(request.await_args.kwargs["crop"], body.crop.model_dump())
        self.assertEqual(session.in_flight, 0)

    async def test_timeout_and_unsupported(self):
        session = unittest.mock.Mock(device={"capabilities": ["drive_uia"]}, owner=object(), stopped=False)
        request = AsyncMock(return_value={"elements": []})
        with patch("partyline.desktop_drive_semantic.request_uia", new=request), \
             patch("partyline.desktop_drive_semantic.time.monotonic", side_effect=[0, 1]):
            with self.assertRaisesRegex(SemanticActionError, "Timed out waiting for text='ready'"):
                await execute_wait_for(session, {"text": "ready", "timeout_ms": 250})
        session.device = {"capabilities": []}
        with self.assertRaisesRegex(SemanticActionError, "UI Automation support"):
            await execute_wait_for(session, {"text": "ready"})
