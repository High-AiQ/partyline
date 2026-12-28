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

    def test_automation_id_fallback_and_interactive_role_priority(self):
        elements = [
            {"role": "Heading", "name": "Settings", "cx": 1, "cy": 1},
            {"role": "Button", "name": "Settings", "cx": 2, "cy": 2},
            {"role": "Button", "name": "", "automation_id": "Settings", "cx": 3, "cy": 3},
            {"role": "Button", "name": "", "automation_id": "view_42", "cx": 4, "cy": 4},
            {"role": "Link", "name": "Cancel", "automation_id": "Settings", "cx": 5, "cy": 5},
        ]
        # Interactive role beats passive heading; explicit name beats fallback automation_id.
        self.assertEqual(match_elements(elements, name="settings", clickable_only=True),
                         [elements[1], elements[0], elements[2]])
        self.assertEqual(match_elements(elements, name="view_42", clickable_only=True), [])
        # Role filter overrides priority.
        self.assertEqual(match_elements(elements, name="settings", role="Heading", clickable_only=True),
                         [elements[0]])
        # Fallback automation_id works when it is the only matching element.
        auto_only = [{"role": "Button", "name": "  ", "automation_id": "ExpandAll", "cx": 9, "cy": 8}]
        self.assertEqual(match_elements(auto_only, name="expandall", clickable_only=True), auto_only)
        # Non-clickable matching ignores automation_id fallback when query is omitted.
        self.assertEqual(match_elements(auto_only, name="expandall", clickable_only=False), [])

    async def test_click_prefers_single_interactive_control_over_passive_ties(self):
        session = unittest.mock.Mock(device={"capabilities": ["drive_uia"]})
        session.hud, session.command = AsyncMock(), AsyncMock()
        heading_and_btn = [
            {"role": "Heading", "name": "Settings", "cx": 10, "cy": 10},
            {"role": "Text", "name": "Settings", "cx": 11, "cy": 11},
            {"role": "Button", "name": "Settings", "cx": 25, "cy": 30},
        ]
        with patch("partyline.desktop_drive_semantic.request_uia",
                   new=AsyncMock(return_value={"elements": heading_and_btn})):
            picked = await execute_click_element(session, {"name": "Settings", "exact": True})
        self.assertEqual((picked["x"], picked["y"], picked["role"]), (25, 30, "Button"))

        # Two interactive controls still fail closed as ambiguous.
        two_btns = [*heading_and_btn, {"role": "Link", "name": "Settings", "cx": 40, "cy": 50}]
        with patch("partyline.desktop_drive_semantic.request_uia",
                   new=AsyncMock(return_value={"elements": two_btns})):
            with self.assertRaises(SemanticActionError) as caught:
                await execute_click_element(session, {"name": "Settings"})
        self.assertEqual(caught.exception.code, "ambiguous")

        # An unknown role alongside an interactive control remains ambiguous.
        unknown_tie = [
            {"role": "Button", "name": "Settings", "cx": 25, "cy": 30},
            {"role": "CustomControl", "name": "Settings", "cx": 55, "cy": 60},
        ]
        with patch("partyline.desktop_drive_semantic.request_uia",
                   new=AsyncMock(return_value={"elements": unknown_tie})):
            with self.assertRaises(SemanticActionError) as caught:
                await execute_click_element(session, {"name": "Settings"})
        self.assertEqual(caught.exception.code, "ambiguous")

        # Error codes on common semantic failures.
        with patch("partyline.desktop_drive_semantic.request_uia",
                   new=AsyncMock(return_value={"elements": [], "elements_truncated": True})):
            with self.assertRaises(SemanticActionError) as caught:
                await execute_click_element(session, {"name": "Settings"})
        self.assertEqual(caught.exception.code, "truncated_no_match")
        self.assertIn("'Settings'", str(caught.exception))
        self.assertIn("click(x, y)", str(caught.exception))
        self.assertIn("crop", str(caught.exception))
        self.assertNotIn("index=0", str(caught.exception))
        single_btn = {"elements": [{"role": "Button", "name": "Go", "cx": 1, "cy": 1}]}
        with patch("partyline.desktop_drive_semantic.request_uia",
                   new=AsyncMock(return_value=single_btn)):
            with self.assertRaises(SemanticActionError) as caught:
                await execute_click_element(session, {"name": "Missing"})
            self.assertEqual(caught.exception.code, "no_match")
            with self.assertRaises(SemanticActionError) as caught:
                await execute_click_element(session, {"name": "Go", "index": 3})
            self.assertEqual(caught.exception.code, "out_of_range")

        # Collapsed whitespace and clipped fallback IDs work directly through execute_click_element.
        spaced = [{"role": "Button", "name": "Expand  all", "cx": 15, "cy": 25}]
        with patch("partyline.desktop_drive_semantic.request_uia",
                   new=AsyncMock(return_value={"elements": spaced})):
            hit = await execute_click_element(session, {"name": "Expand all", "exact": True})
        self.assertEqual((hit["x"], hit["y"]), (15, 25))
        clipped_el = [{"role": "Button", "name": "", "automation_id": "a" * 90, "cx": 18, "cy": 28}]
        with patch("partyline.desktop_drive_semantic.request_uia",
                   new=AsyncMock(return_value={"elements": clipped_el})):
            hit = await execute_click_element(session, {"name": "a" * 39 + "\u2026", "exact": True})
        self.assertEqual((hit["x"], hit["y"]), (18, 28))

        # Unique prefix over another partial match remains ambiguous (fail closed).
        partial = [
            {"role": "Button", "name": "Save dialog", "cx": 1, "cy": 2},
            {"role": "Button", "name": "Apply Save", "cx": 3, "cy": 4},
        ]
        with patch("partyline.desktop_drive_semantic.request_uia",
                   new=AsyncMock(return_value={"elements": partial})):
            with self.assertRaises(SemanticActionError) as caught:
                await execute_click_element(session, {"name": "Save"})
        self.assertEqual(caught.exception.code, "ambiguous")

        # Literal ellipsis never weakens exact clicks against an unclipped name.
        reset_only = [{"role": "Button", "name": "Reset all settings", "cx": 12, "cy": 22}]
        with patch("partyline.desktop_drive_semantic.request_uia",
                   new=AsyncMock(return_value={"elements": reset_only})):
            with self.assertRaises(SemanticActionError) as caught:
                await execute_click_element(session, {"name": "Reset\u2026", "exact": True})
        self.assertEqual(caught.exception.code, "no_match")

        # Exact clipped display names (80 chars) match literally; exact explicit outranks fallback ID.
        long_named = [{"role": "Button", "name": "b" * 95, "cx": 14, "cy": 24}]
        with patch("partyline.desktop_drive_semantic.request_uia",
                   new=AsyncMock(return_value={"elements": long_named})):
            hit = await execute_click_element(session, {"name": "b" * 79 + "\u2026", "exact": True})
        self.assertEqual((hit["x"], hit["y"]), (14, 24))
        explicit_vs_auto = [
            {"role": "Button", "name": "Settings", "cx": 1, "cy": 2},
            {"role": "Button", "name": "", "automation_id": "Settings", "cx": 9, "cy": 8},
        ]
        with patch("partyline.desktop_drive_semantic.request_uia",
                   new=AsyncMock(return_value={"elements": explicit_vs_auto})):
            hit = await execute_click_element(session, {"name": "Settings", "exact": True})
        self.assertEqual((hit["x"], hit["y"]), (1, 2))

    def test_icon_glyphs_are_ignored_unless_they_are_the_whole_label(self):
        titled = {"role": "Button", "name": "\ue70e Show  table \uf8ff", "cx": 1, "cy": 2}
        icon = {"role": "Button", "name": "\ue70e", "cx": 3, "cy": 4}
        for name in ("Show table", "\ue70e Show table", "\ue70eshow table", "Sh\ue70eow table"):
            self.assertEqual(match_elements([titled, icon], name=name, exact=True), [titled], name)
        self.assertEqual(match_elements([titled, icon], name="\ue70e", exact=True), [icon])
        self.assertEqual(match_elements([icon], name="Save"), [])

    async def test_pasted_compact_lines_resolve_to_the_inner_label(self):
        session = unittest.mock.Mock(device={"capabilities": ["drive_uia"]})
        session.hud, session.command = AsyncMock(), AsyncMock()

        def control(role, name, cx):
            return {"role": role, "name": name, "cx": cx, "cy": 5}

        async def click(elements, **args):
            with patch("partyline.desktop_drive_semantic.request_uia",
                       new=AsyncMock(return_value={"elements": elements})):
                return (await execute_click_element(session, args))["x"]

        elements = [control("Text", "Show table", 1), control("Button", "\ue70e Show table", 2),
                    control("DataItem", "Age", 3), control("MenuItem", "Audiences", 4),
                    control("Button", "Edit settings", 5), control("Edit", "Name", 6),
                    control("Button", 'Open "Advanced settings"', 7), control(None, "Loose", 8)]
        for name, x in (('Button "Show table"', 2), ('DataItem "Age"', 3),
                        ('MenuItem "Audiences" (412,88)', 4),
                        ('Button "Edit settings" (10,20) [focused]', 5),
                        ('button "Edit settings" (-10, 20)', 5),
                        ('Edit "Name" (1,2) ="say "hi"" [focused,toggle=on]', 6),
                        ('Button "Open "Advanced settings"" (1,2)', 7), ('Element "Loose" (1,2)', 8)):
            self.assertEqual(await click(elements, name=name, exact=True), x, name)
        # An explicit role wins over the pasted one, and a real name shaped like a line matches directly.
        self.assertEqual(await click(elements, name='Button "Show table"', role="Text"), 1)
        literal = [control("Button", "Save", 1), control("Link", 'Button "Save"', 2)]
        self.assertEqual(await click(literal, name='Button "Save"'), 2)
        for name in ('Button ""', 'Button " " (1,2)', 'Button "\u00a0"',
                     'Link "Show table"', 'Button "Missing"', '"Age"'):
            with self.assertRaises(SemanticActionError) as caught:
                await click(elements, name=name)
            self.assertEqual(caught.exception.code, "no_match", name)

    async def test_cached_snapshot_settles_complete_or_indexed_uncropped_matches(self):
        session = unittest.mock.Mock(device={"capabilities": ["drive_uia"]})
        session.hud, session.command = AsyncMock(), AsyncMock()

        def snapshot(*xs, **extra):
            return {"elements": [{"role": "Button", "name": "Save", "cx": x, "cy": 5} for x in xs], **extra}

        crop = {"x": 5, "y": 5, "width": 10, "height": 10}
        for cached, args, reused in (
                (snapshot(1), {}, True), (snapshot(1), {"name": 'Button "Save" (1,5)'}, True),
                (None, {}, False), ({}, {}, False), (snapshot(), {}, False),
                (snapshot(1, elements_truncated=True), {}, True),
                (snapshot(1, elements_truncated=True), {"name": "Sav"}, False),
                (snapshot(1, 2, elements_truncated=True), {}, False),
                (snapshot(1, elements_truncated=True), {"index": 0}, True),
                (snapshot(1, 2, elements_truncated=True), {"index": 0}, True),
                (snapshot(1, elements_truncated=True), {"index": 1}, False),
                (snapshot(1, elements_truncated=True), {"index": 0, "crop": crop}, False),
                (snapshot(1, elements_truncated=True, elements_error="timed out"), {"index": 0}, False),
                (snapshot(1, elements_error="timed out"), {}, False),
                (snapshot(1), {"crop": crop}, False),
                (snapshot(1, 2), {}, False), (snapshot(1), {"index": 1}, False)):
            request = AsyncMock(return_value=snapshot(*([9] if "index" not in args else [9, 9])))
            with patch("partyline.desktop_drive_semantic.request_uia", new=request):
                hit = await execute_click_element(session, {"name": "Save", **args}, cached_uia=cached)
            self.assertEqual((hit["x"], request.await_count), (1, 0) if reused else (9, 1), (cached, args))
            if not reused:
                request.assert_awaited_with(session, max_elements=250, crop=args.get("crop"))

    async def test_truncated_snapshot_cannot_prove_uniqueness_or_absence(self):
        from types import SimpleNamespace

        session = unittest.mock.Mock(device={"capabilities": ["drive_uia"]}, owner=object(), stopped=False)
        session.hud, session.command = AsyncMock(), AsyncMock()
        def control(role, name, x):
            return {"role": role, "name": name, "cx": x, "cy": 2}

        truncated = {"elements_truncated": True, "elements": [
            control("Text", "Open", 1), control("Button", "Open", 2), control("Button", "Open file", 3),
            control("Button", "Close", 4), control("Link", "Close", 5),
            control("Text", "Total", 6), control("Text", "Total", 7), control("Button", "Save", 8)]}
        request = AsyncMock(return_value=truncated)
        with patch("partyline.desktop_drive_semantic.request_uia", new=request):
            for args in ({"name": "Missing"}, {"name": "Open f"}, {"name": "Close"}, {"name": "Total"}):
                for cached in (None, truncated):
                    with self.subTest(args):
                        with self.assertRaises(SemanticActionError) as caught:
                            await execute_click_element(session, args, cached_uia=cached)
                        expected_code = "truncated_no_match" if args["name"] == "Missing" else "truncated"
                        self.assertEqual(caught.exception.code, expected_code)
                        msg = str(caught.exception)
                        if expected_code == "truncated_no_match":
                            self.assertIn("'Missing'", msg)
                            self.assertIn("click(x, y)", msg)
                            self.assertIn("crop", msg)
                            self.assertNotIn("index=0", msg)
                        elif args["name"] == "Open f":
                            self.assertIn('Button "Open file" (3,2)', msg)
                        elif args["name"] == "Close":
                            self.assertIn('Button "Close" (4,2)', msg)
                            self.assertIn('Link "Close" (5,2)', msg)
                        elif args["name"] == "Total":
                            self.assertIn('Text "Total" (6,2)', msg)
                            self.assertIn('Text "Total" (7,2)', msg)
            many = {
                "elements_truncated": True,
                "elements": [control("Button", f"Row {i}", i) for i in range(7)],
            }
            request.return_value = many
            with self.assertRaises(SemanticActionError) as caught:
                await execute_click_element(session, {"name": "Row"})
            self.assertEqual(caught.exception.code, "truncated")
            msg = str(caught.exception)
            self.assertIn("(7 matches for 'Row'; native pixel coords)", msg)
            self.assertIn('Button "Row 4" (4,2)', msg)
            self.assertNotIn('Button "Row 5" (5,2)', msg)
            self.assertIn("coordinate space", msg)
            # Decorative unfocused empty-name Pane matched via automation_id is still listed with center.
            pane = {"role": "Pane", "name": "", "automation_id": "SettingsPane",
                    "cx": 800, "cy": 450, "focused": False}
            request.return_value = {"elements_truncated": True, "elements": [pane]}
            with self.assertRaises(SemanticActionError) as caught:
                await execute_click_element(session, {"name": "Settings"})
            self.assertEqual(caught.exception.code, "truncated")
            pane_msg = str(caught.exception)
            self.assertIn('Pane "SettingsPane" (800,450)', pane_msg)
            self.assertIn("native pixel coords", pane_msg)
            self.assertIn("coordinate space", pane_msg)
            self.assertNotIn("): .", pane_msg)
            from partyline.desktop_drive_problems import truncated_match_error
            from partyline.desktop_drive_uia import compact_elements
            fallback_msg, fallback_code = truncated_match_error(
                "Panel", [{"role": "Group", "name": "", "cx": 10, "cy": 20}], compact_elements)
            self.assertEqual(fallback_code, "truncated")
            self.assertIn("Group (10,20)", fallback_msg)
            request.return_value = truncated
            session.command.assert_not_awaited()
            # A unique exact name resolves, from the turn's own snapshot without another request.
            for args, x in (({"name": "Save"}, 8), ({"name": "Open"}, 2),
                            ({"name": "Open", "role": "Text"}, 1),
                            ({"name": "Close", "role": "Link"}, 5), ({"name": 'Link "Close" (5,2)'}, 5)):
                for cached, requests in ((None, 1), (truncated, 0)):
                    with self.subTest(args, requests=requests):
                        request.reset_mock()
                        hit = await execute_click_element(session, args, cached_uia=cached)
                        self.assertEqual((hit["x"], request.await_count), (x, requests))
            clock = SimpleNamespace(monotonic=unittest.mock.Mock(side_effect=[0, 0, 0, 1]))
            with patch("partyline.desktop_drive_semantic.time", clock):
                with self.assertRaisesRegex(SemanticActionError, "Timed out waiting for gone"):
                    await execute_wait_for(session, {"gone": "Loading", "timeout_ms": 250})

    async def test_probe_is_bounded_and_late_match_is_rejected(self):
        import asyncio
        from types import SimpleNamespace

        session = unittest.mock.Mock(device={"capabilities": ["drive_uia"]}, owner=object(), stopped=False)
        timeout = asyncio.timeout
        request = AsyncMock()

        async def blocked(*args, **kwargs):
            await asyncio.Event().wait()

        timer = patch("partyline.desktop_drive_semantic.asyncio.timeout", side_effect=lambda _: timeout(0))
        with patch("partyline.desktop_drive_semantic.request_uia", new=blocked), timer as bound:
            with self.assertRaisesRegex(SemanticActionError, "Timed out waiting for text='Ready'"):
                await execute_wait_for(session, {"text": "Ready", "timeout_ms": 250})
            self.assertLessEqual(bound.call_args.args[0], 0.25)
        request.return_value = {"window": {"title": "Ready"}, "elements": []}
        clock = SimpleNamespace(monotonic=unittest.mock.Mock(side_effect=[0, 0, 1]))
        with patch("partyline.desktop_drive_semantic.request_uia", new=request), \
             patch("partyline.desktop_drive_semantic.time", clock):
            with self.assertRaisesRegex(SemanticActionError, "Timed out waiting"):
                await execute_wait_for(session, {"text": "Ready", "timeout_ms": 250})


from tests.test_desktop_drive_agent_ops import AgentOpsCase, act_body  # noqa: E402


class SemanticIntegrationTests(AgentOpsCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.session.device["capabilities"] = ["drive", "drive_uia"]

    async def test_batch_refreshes_coordinates_and_crops_followup(self):
        import base64
        import io

        from PIL import Image

        from partyline import desktop_drive_agent_ops as ops
        from partyline.desktop_drive_uia import resolve_uia

        from tests.test_desktop_drive_agent_ops import jpeg

        async def next_frame(turn):
            return self.session.latest[0], jpeg(size=(800, 400))

        self.session.frame_for_turn = next_frame
        original = self.session._send_raw
        requests = []

        async def send(wire):
            if wire["type"] == "drive_uia_request":
                requests.append(wire)
                x = 10 if len(requests) == 1 else 33
                resolve_uia(self.session, {"req_id": wire["req_id"], "ok": True,
                                           "elements": [{"name": "Open", "role": "Button",
                                                         "cx": x, "cy": 20}]})
            else:
                await original(wire)

        crop = ops.CropBox(x=50, y=25, width=40, height=30)
        with patch.object(self.session, "_send_raw", side_effect=send):
            result = await ops.act(self.session, None, act_body(
                ("click_element", {"name": "Open"}), ("click_element", {"name": "Open"}), crop=crop))
        self.assertTrue(result["ok"])
        self.assertEqual([args["x"] for verb, args in self.commands() if verb == "click"], [10, 33])
        self.assertEqual(requests[-1]["crop"], crop.model_dump())
        self.assertEqual(result["elements"][0]["cx"], 33)
        image = Image.open(io.BytesIO(base64.b64decode(result["image_b64"])))
        self.assertEqual(image.size, (result["crop_region"]["width"] * 8,
                                      result["crop_region"]["height"] * 8))
        self.assertLess(image.width, 800)

    async def test_wait_polls_until_changed(self):
        from partyline import desktop_drive_agent_ops as ops
        from partyline.desktop_drive_uia import resolve_uia

        calls = []
        original = self.session._send_raw

        async def send(wire):
            if wire["type"] == "drive_uia_request":
                calls.append(wire)
                elements = [{"name": "Loading"}] if len(calls) == 1 else [{"name": "Ready"}]
                resolve_uia(self.session, {"req_id": wire["req_id"], "ok": True, "elements": elements})
            else:
                await original(wire)

        async def instant_sleep(delay):
            pass

        with patch.object(self.session, "_send_raw", side_effect=send), \
             patch("partyline.desktop_drive_semantic.asyncio.sleep", instant_sleep):
            result = await ops.act(self.session, None, act_body(
                ("wait_for", {"text": "Ready", "gone": "Loading"}), look_after=False))
        self.assertTrue(result["ok"])
        self.assertEqual(len(calls), 2)

    async def test_wait_aborts_on_takeover_and_stop(self):
        import asyncio

        from fastapi import HTTPException

        from partyline import desktop_drive_agent_ops as ops
        from partyline.desktop_drive_events import Owner
        from partyline.desktop_drive_protocol import UserInput

        for stop in (False, True):
            self.session.stopped = False
            self.session.owner = Owner(owner_label="worker", device_id="d", user_id=1,
                                       conv_id="line", attachment_id="att")
            pending = asyncio.Event()
            original = self.session._send_raw

            async def send(wire, pending=pending, original=original):
                if wire["type"] == "drive_uia_request":
                    pending.set()
                else:
                    await original(wire)

            with patch.object(self.session, "_send_raw", side_effect=send):
                task = asyncio.create_task(ops.act(self.session, None, act_body(
                    ("wait_for", {"text": "Ready"}), look_after=False)))
                await pending.wait()
                if stop:
                    await self.session.stop("Stopped", online=False)
                else:
                    event = UserInput(kind="click", session_id=self.session.id, x=1, y=1)
                    await self.session.user_input(event)
                with self.assertRaises(HTTPException) as caught:
                    await task
                self.assertEqual(caught.exception.status_code, 409)


from tests import test_desktop_drive_agent_ops as agent_fixtures  # noqa: E402
from tests import test_desktop_drive_routes as route_fixtures  # noqa: E402


class SemanticRouteTests(route_fixtures.DesktopFixture):
    grant = agent_fixtures.RouteTests.grant

    def test_find_and_validation_over_http(self):
        from concurrent.futures import ThreadPoolExecutor

        line = route_fixtures.LINE
        with self.helper() as (ws, _):
            sid = self.grant(ws)
            self.assertEqual(self.client.post(line + "/find", headers=self.agent,
                                              json={"query": "Open"}).status_code, 501)
            for name, args in (("click_element", {"name": ""}), ("wait_for", {}),
                               ("wait_for", {"text": "Ready", "timeout_ms": 100})):
                response = self.client.post(line + "/act", headers=self.agent,
                                            json={"actions": [{"name": name, "args": args}]})
                self.assertEqual(response.status_code, 422)
            self.hub.drive.active.device["capabilities"].append("drive_uia")
            for compact in (False, True):
                with ThreadPoolExecutor(1) as pool:
                    future = pool.submit(self.client.post, line + "/find", headers=self.agent, json={
                        "query": "open", "role": "Button", "exact": True, "compact": compact,
                        "crop": {"x": 50, "y": 25, "width": 40, "height": 30}, "limit": 1})
                    wire = ws.receive_json()
                    self.assertEqual(wire["crop"]["width"], 40)
                    elements = [{"name": "Open", "role": "Button", "cx": x, "cy": x + 1}
                                for x in (1, 3)]
                    ws.send_json({"type": "drive_uia_result", "session_id": sid, "req_id": wire["req_id"],
                                  "ok": True, "elements": elements})
                    response = future.result(timeout=5)
                self.assertEqual(response.status_code, 200)
                result = response.json()
                self.assertEqual(result["total_matches"], 2)
                self.assertEqual(len(result["matches"]), 1)
                self.assertIsInstance(result["matches"][0], str if compact else dict)
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(self.client.post, line + "/find", headers=self.agent,
                                     json={"query": "Open"})
                wire = ws.receive_json()
                ws.send_json({"type": "drive_user_input", "session_id": sid, "kind": "click", "x": 1, "y": 1})
                self.assertEqual(ws.receive_json()["status"], "paused")
                ws.send_json({"type": "drive_uia_result", "session_id": sid, "req_id": wire["req_id"],
                              "ok": True, "elements": []})
                self.assertEqual(future.result(timeout=5).status_code, 409)
