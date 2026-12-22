"""Tests for token-efficient MCP defaults and guidance on desktop_look / desktop_act."""

import io
import json
import unittest

from partyline.desktop_drive_uia import budget_snapshot, compact_elements
from partyline.mcp import tools_desktop
from partyline.mcp.server import MCPServer
from tests.test_mcp import FakeClient


def _uia_elements(count):
    return [{"role": "Button", "name": f"Button {i}", "cx": 10 + i * 20, "cy": 30}
            for i in range(count)]


def _compact(count):
    return compact_elements(_uia_elements(count))


class StubDesktopClient(FakeClient):
    def __init__(self, reply_factory):
        super().__init__()
        self._reply_factory = reply_factory

    def request(self, method, path, payload=None, timeout=30):
        self.requests.append((method, path, payload, timeout))
        return self._reply_factory(method, path, payload, timeout)


class DesktopMcpEfficiencyTests(unittest.TestCase):
    def test_desktop_act_default_omits_image_when_rich_uia_returned(self):
        elements = _uia_elements(3)
        client = StubDesktopClient(lambda *_: {
            "ok": True,
            "file": {"id": "frame-1"},
            "elements": list(elements),
            "image_b64": "QUJD",
        })
        result = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertNotIn("_mcp_image", result)
        self.assertNotIn("image_b64", result)
        self.assertEqual(result["image_omitted"], tools_desktop.UIA_IMAGE_OMITTED)
        self.assertEqual(result["elements"], _compact(3))
        self.assertEqual(result["file"], {"id": "frame-1"})
        self.assertNotIn("include_image", client.requests[-1][2])
        self.assertIs(client.requests[-1][2]["compact"], True)

        # Verify through MCPServer that no image block is emitted.
        output = io.StringIO()
        server = MCPServer(client, output)
        server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "extras", "arguments": {
                "op": "desktop_act", "args": {"actions": [{"name": "wait"}]}}}})
        content = json.loads(output.getvalue().splitlines()[-1])["result"]["content"]
        self.assertEqual([block["type"] for block in content], ["text"])
        body = json.loads(content[0]["text"])
        self.assertEqual(body["image_omitted"], tools_desktop.UIA_IMAGE_OMITTED)
        self.assertEqual(body["elements"], _compact(3))
        self.assertEqual(body["file"], {"id": "frame-1"})

    def test_desktop_act_oversized_frame_without_image_b64_respects_uia_default_and_explicit_true(self):
        cap_message = "frame too large to inline; crop or fetch `file`"
        elements = _uia_elements(4)
        client = StubDesktopClient(lambda *_: {
            "ok": True,
            "file": {"id": "frame-big"},
            "elements": list(elements),
            "image_omitted": cap_message,
        })
        default_result = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertNotIn("_mcp_image", default_result)
        self.assertEqual(default_result["image_omitted"], tools_desktop.UIA_IMAGE_OMITTED)
        self.assertEqual(default_result["file"], {"id": "frame-big"})
        self.assertEqual(default_result["elements"], _compact(4))

        explicit_result = tools_desktop.call(client, "desktop_act", {
            "actions": [{"name": "wait"}], "include_image": True})
        self.assertNotIn("_mcp_image", explicit_result)
        self.assertEqual(explicit_result["image_omitted"], cap_message)
        self.assertEqual(explicit_result["file"], {"id": "frame-big"})
        self.assertEqual(explicit_result["elements"], _compact(4))

    def test_desktop_act_default_attaches_image_when_uia_sparse_missing_or_errored(self):
        cases = [
            ("empty_elements", {"elements": []}),
            ("two_elements", {"elements": _uia_elements(2)}),
            ("missing_elements", {}),
            ("non_list_elements", {"elements": "not-a-list"}),
            ("elements_error", {"elements_error": "UI elements unavailable"}),
            ("elements_with_error", {"elements": _uia_elements(5), "elements_error": "partial"}),
        ]
        for label, extra in cases:
            with self.subTest(case=label):
                client = StubDesktopClient(lambda *_, extra=extra: {
                    "ok": True,
                    "file": {"id": "frame-1"},
                    "image_b64": "QUJD",
                    **extra,
                })
                result = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
                self.assertEqual(result["_mcp_image"], {"data": "QUJD", "mimeType": "image/jpeg"})
                self.assertNotIn("image_omitted", result)
                self.assertNotIn("image_b64", result)

    def test_desktop_act_explicit_include_image_true_always_attaches_image(self):
        client = StubDesktopClient(lambda *_: {
            "ok": True,
            "file": {"id": "frame-2"},
            "elements": _uia_elements(6),
            "image_b64": "QUJD",
        })
        result = tools_desktop.call(client, "desktop_act", {
            "actions": [{"name": "wait"}], "include_image": True})
        self.assertEqual(result["_mcp_image"], {"data": "QUJD", "mimeType": "image/jpeg"})
        self.assertNotIn("image_omitted", result)
        self.assertIs(client.requests[-1][2]["include_image"], True)

    def test_desktop_act_explicit_include_image_false_forwards_and_omits_image(self):
        client = StubDesktopClient(lambda *_: {
            "ok": True,
            "file": {"id": "frame-3"},
            "elements": _uia_elements(6),
        })
        result = tools_desktop.call(client, "desktop_act", {
            "actions": [{"name": "wait"}], "include_image": False})
        self.assertIs(client.requests[-1][2]["include_image"], False)
        self.assertNotIn("_mcp_image", result)
        self.assertNotIn("image_omitted", result)
        self.assertEqual(len(result["elements"]), 6)

    def test_desktop_look_default_attaches_image_even_with_rich_uia(self):
        client = StubDesktopClient(lambda *_: {
            "file": {"id": "frame-4"},
            "elements": _uia_elements(6),
            "image_b64": "QUJD",
        })
        result = tools_desktop.call(client, "desktop_look", {})
        self.assertEqual(result["_mcp_image"], {"data": "QUJD", "mimeType": "image/jpeg"})
        self.assertNotIn("image_omitted", result)
        self.assertEqual(len(result["elements"]), 6)

    def test_tool_list_describes_batching_and_uia_include_image_guidance(self):
        tools = {tool["name"]: tool for tool in tools_desktop.tool_list()}

        look = tools["desktop_look"]
        look_props = look["inputSchema"]["properties"]
        self.assertIn("UI Automation", look["description"])
        self.assertIn("(cx, cy)", look["description"])
        self.assertIn("include_image=false", look["description"])
        self.assertIn("crop=", look["description"])
        self.assertIn("window, form, table or region", look["description"])
        self.assertIn("full-screen screenshot", look["description"])
        self.assertIn("sharper", look["description"])
        crop_description = look_props["crop"]["description"]
        self.assertIn("relevant window, form, table or region", crop_description)
        self.assertIn("saves image tokens", crop_description)
        self.assertIn("keeps small text sharp", crop_description)
        self.assertIn('Role "Name" (cx,cy)', look_props["include_elements"]["description"])
        self.assertIn("compact", look_props["include_elements"]["description"])
        self.assertIn("description", look_props["include_image"])
        self.assertIn("false", look_props["include_image"]["description"])

        act = tools["desktop_act"]
        act_props = act["inputSchema"]["properties"]
        self.assertIn("Batch up to 12", act["description"])
        self.assertIn("include_image", act["description"])
        self.assertIn("UIA", act["description"])
        self.assertIn("look_after=false", act["description"])
        self.assertIn("desktop_look(crop=", act["description"])
        self.assertIn("full-screen screenshot", act["description"])
        self.assertNotIn("crop", act_props)
        self.assertIn("Batch up to 12", act_props["actions"]["description"])
        self.assertIn("false", act_props["look_after"]["description"])
        self.assertIn("UIA", act_props["include_image"]["description"])


def _browser_payload():
    """A realistic verbose browser UIA snapshot: 68 controls plus echo/empty boilerplate."""
    elements = []
    for i in range(68):
        if i % 3 == 0:
            elements.append({"role": "Pane", "name": "", "value": "", "automation_id": f"view_{1000 + i}",
                             "x": i, "y": 5, "w": 200, "h": 40, "cx": i + 100, "cy": 25,
                             "enabled": True, "focused": False, "selected": False, "id": f"0.{i}"})
        else:
            elements.append({"role": "Button" if i % 2 else "Edit", "name": f"Control number {i}",
                             "value": "" if i % 2 else f"https://example.test/page/{i}",
                             "automation_id": f"view_{2000 + i}", "x": i, "y": 5, "w": 90, "h": 30,
                             "cx": 50 + i * 12, "cy": 30, "enabled": True, "focused": False,
                             "selected": False, "password": False, "toggle": None, "expand": None,
                             "id": f"0.{i}"})
    return {"ok": True, "file": {"id": "f1"}, "seq": 7, "width": 1280, "height": 720,
            "window": {"name": "Browser", "x": 0, "y": 0, "w": 1280, "h": 720}, "elements": elements,
            "elements_truncated": False, "held": [], "user_clicks": [], "active_overlay": None,
            "paused_by_user": False, "status": "idle", "summary": "done",
            "conversation": [{"role": "assistant", "kind": "say", "text": "Clicked the button for you"}] * 6}


class CompactElementsTests(unittest.TestCase):
    def test_labels_coords_values_and_flags(self):
        cases = [
            ({"role": "Button", "name": "Minimize", "cx": 1163, "cy": 57, "enabled": True,
              "focused": False, "selected": False, "x": 1, "y": 2, "w": 3, "h": 4, "id": "0.1"},
             'Button "Minimize" (1163,57)'),
            ({"role": "Button", "name": "Forward", "cx": 474, "cy": 78, "enabled": False},
             'Button "Forward" (474,78) [disabled]'),
            ({"role": "Edit", "name": "Address and search bar", "value": "example.test",
              "cx": 817, "cy": 79}, 'Edit "Address and search bar" (817,79) ="example.test"'),
            ({"role": "Edit", "name": "Same", "value": "Same", "cx": 1, "cy": 2}, 'Edit "Same" (1,2)'),
            ({"role": "Tab", "name": "Home", "cx": 5, "cy": 6, "selected": True, "focused": True},
             'Tab "Home" (5,6) [focused,selected]'),
            ({"role": "CheckBox", "name": "Remember", "cx": 5, "cy": 6, "toggle": "on"},
             'CheckBox "Remember" (5,6) [toggle=on]'),
            ({"role": "CheckBox", "name": "Maybe", "cx": 5, "cy": 6, "toggle": "weird"},
             'CheckBox "Maybe" (5,6)'),
            ({"role": "TreeItem", "name": "Folder", "cx": 5, "cy": 6, "expand": "collapsed"},
             'TreeItem "Folder" (5,6) [collapsed]'),
            ({"role": "Button", "name": "NoCoords"}, 'Button "NoCoords"'),
            ({"role": "Image", "cx": 3, "cy": 4}, "Image (3,4)"),
        ]
        for element, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(compact_elements([element]), [expected])

    def test_password_never_leaks_value(self):
        element = {"role": "Edit", "name": "Password", "value": "hunter2-secret", "cx": 512, "cy": 340,
                   "focused": True, "password": True}
        self.assertEqual(compact_elements([element]), ['Edit "Password" (512,340) [focused,password]'])
        self.assertNotIn("hunter2", json.dumps(compact_elements([element])))
        for marker in (1, "true", "yes"):
            element["password"] = marker
            self.assertEqual(compact_elements([element]), ['Edit "Password" (512,340) [focused,password]'])
        unnamed = {"role": "Pane", "value": "secret-value", "password": True, "cx": 1, "cy": 2}
        self.assertEqual(compact_elements([unnamed]), ["Pane (1,2) [password]"])

    def test_automation_id_fallback_and_generic_ids(self):
        self.assertEqual(compact_elements([{"role": "Edit", "automation_id": "view_1012", "cx": 1, "cy": 2}]),
                         ["Edit (1,2)"])
        self.assertEqual(compact_elements([{"role": "Edit", "automation_id": "searchbox", "cx": 1, "cy": 2}]),
                         ['Edit "searchbox" (1,2)'])
        long_id = compact_elements([{"role": "Edit", "automation_id": "a" * 90, "cx": 1, "cy": 2}])[0]
        self.assertEqual(long_id, f'Edit "{"a" * 39}\u2026" (1,2)')
        named = compact_elements([{"role": "Edit", "name": "Name", "automation_id": "searchbox"}])[0]
        self.assertNotIn("searchbox", named)

    def test_drops_empty_decorative_containers_only(self):
        elements = [
            {"role": "Pane", "name": "", "value": "", "cx": 1, "cy": 1},
            {"role": "Group", "name": "  ", "cx": 1, "cy": 1},
            {"role": "Custom", "cx": 1, "cy": 1},
            {"role": "Pane", "name": "Toolbar", "cx": 2, "cy": 2},
            {"role": "Pane", "focused": True, "cx": 3, "cy": 3},
            {"role": "Pane", "password": True, "cx": 4, "cy": 4},
            {"role": "Button", "name": "", "automation_id": "view_9", "cx": 5, "cy": 5},
            "not-a-dict",
        ]
        self.assertEqual(compact_elements(elements), [
            'Pane "Toolbar" (2,2)', "Pane (3,3) [focused]", "Pane (4,4) [password]", "Button (5,5)"])

    def test_whitespace_collapse_and_clipping(self):
        element = {"role": "Text", "name": "  two\n lines\t here ", "value": "x" * 200, "cx": 1, "cy": 2}
        self.assertEqual(compact_elements([element]),
                         [f'Text "two lines here" (1,2) ="{"x" * 79}\u2026"'])
        label = compact_elements([{"role": "Text", "name": "y" * 81, "cx": 1, "cy": 2}])[0]
        self.assertEqual(label, f'Text "{"y" * 79}\u2026" (1,2)')
        edge = compact_elements([{"role": "Text", "name": "z" * 80, "cx": 1, "cy": 2}])[0]
        self.assertEqual(edge, f'Text "{"z" * 80}" (1,2)')

    def test_budget_snapshot_handles_dict_and_string_elements(self):
        dicts = {"elements": [{"role": "Button", "name": "N" * 80, "cx": i, "cy": 1} for i in range(600)]}
        budget_snapshot(dicts)
        self.assertTrue(dicts["elements_truncated"])
        self.assertTrue(0 < len(dicts["elements"]) < 600)
        strings = {"elements": compact_elements(dicts["elements"] * 3)}
        budget_snapshot(strings)
        self.assertTrue(strings["elements_truncated"])
        self.assertTrue(all(isinstance(line, str) for line in strings["elements"]))
        self.assertTrue(0 < len(strings["elements"]) < 600)
        small = {"elements": ['Button "OK" (1,2)']}
        budget_snapshot(small)
        self.assertEqual(small, {"elements": ['Button "OK" (1,2)']})


class McpSnapshotCompactionTests(unittest.TestCase):
    def test_realistic_browser_payload_shrinks_at_least_4x(self):
        raw = _browser_payload()
        before = len(json.dumps(raw))
        result = tools_desktop.with_image(_browser_payload())
        after = len(json.dumps(result))
        self.assertGreaterEqual(before / after, 4, (before, after))
        self.assertTrue(all(isinstance(line, str) for line in result["elements"]))
        self.assertLess(len(result["elements"]), 68)
        self.assertEqual(result["window"]["name"], "Browser")

    def test_empty_decorative_containers_do_not_trigger_auto_omit(self):
        panes = [{"role": "Pane", "name": "", "cx": i, "cy": 1} for i in range(10)]
        real = _uia_elements(3)
        for label, elements, omitted in (("only_panes", panes, False), ("two_real", panes + real[:2], False),
                                         ("three_real", panes + real, True)):
            with self.subTest(case=label):
                client = StubDesktopClient(lambda *_, e=elements: {
                    "ok": True, "elements": list(e), "image_b64": "QUJD"})
                result = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
                self.assertEqual("image_omitted" in result, omitted)
                self.assertEqual("_mcp_image" in result, not omitted)

    def test_conversation_and_noise_keys_trimmed(self):
        reply = {"ok": True, "status": "idle", "summary": "s", "executed": [{"name": "wait"}],
                 "screen_changed": True, "seq": 3, "width": 10, "height": 10, "file": {"id": "f"},
                 "held": [], "user_clicks": [], "active_overlay": None, "paused_by_user": False,
                 "elements_truncated": False,
                 "conversation": [{"role": "assistant", "kind": "say", "text": "echo"}]}
        result = tools_desktop.with_image(dict(reply))
        for key in ("conversation", "held", "user_clicks", "active_overlay", "paused_by_user",
                    "elements_truncated"):
            self.assertNotIn(key, result)
        for key in ("ok", "status", "summary", "executed", "screen_changed", "seq", "width", "height",
                    "file"):
            self.assertEqual(result[key], reply[key])

    def test_human_conversation_and_nonempty_state_preserved(self):
        human = {"role": "user", "kind": "say", "text": "please click save"}
        clicks = [{"x": 1, "y": 2}]
        reply = {"conversation": [{"role": "assistant", "kind": "say", "text": "echo"}, human],
                 "held": ["shift"], "user_clicks": clicks, "active_overlay": {"text": "hi"},
                 "paused_by_user": True, "elements_truncated": True, "elements": _uia_elements(1)}
        result = tools_desktop.with_image(reply)
        self.assertEqual(result["conversation"], [human])
        self.assertEqual(result["held"], ["shift"])
        self.assertEqual(result["user_clicks"], clicks)
        self.assertEqual(result["active_overlay"], {"text": "hi"})
        self.assertIs(result["paused_by_user"], True)
        self.assertIs(result["elements_truncated"], True)
        self.assertEqual(result["elements"], _compact(1))

    def test_non_dict_elements_and_replies_untouched(self):
        self.assertEqual(tools_desktop.with_image({"elements": "x"})["elements"], "x")
        self.assertEqual(tools_desktop.with_image({"elements": []})["elements"], [])
        self.assertEqual(tools_desktop.with_image([1]), [1])


if __name__ == "__main__":
    unittest.main()
