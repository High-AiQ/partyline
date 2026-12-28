"""Tests for token-efficient MCP defaults and guidance on desktop_look / desktop_act."""

import io
import json
import unittest

from partyline.desktop_drive_routes import Drive
from partyline.desktop_drive_uia import budget_snapshot, compact_elements
from partyline.mcp import desktop_format, tools_desktop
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
    def setUp(self):
        desktop_format.reset_tracker()

    def test_desktop_drive_schema_and_sub_goal_defaults(self):
        drive = next(t for t in tools_desktop.tool_list() if t["name"] == "desktop_drive")
        properties = drive["inputSchema"]["properties"]
        self.assertEqual({k: properties["instruction"][k] for k in ("type", "minLength", "maxLength")},
                         {"type": "string", "minLength": 1, "maxLength": 280})
        self.assertEqual({k: properties["max_turns"][k] for k in ("default", "minimum", "maximum")},
                         {"default": 6, "minimum": 1, "maximum": 12})
        self.assertIs(properties["read_only"]["default"], False)
        self.assertEqual(properties["skip_step_eval"]["type"], "boolean")
        self.assertNotIn("default", properties["skip_step_eval"])
        self.assertIn("Decision Model", properties["skip_step_eval"]["description"])
        self.assertIn("step_done", properties["skip_step_eval"]["description"])
        self.assertIn("pure-navigation read_only=true", properties["skip_step_eval"]["description"])
        self.assertIn("skip_step_eval=false", properties["skip_step_eval"]["description"])
        self.assertIs(properties["include_final_elements"]["default"], True)
        self.assertEqual(drive["inputSchema"]["required"], ["instruction"])
        for phrase in ("Secondary visual/delegated path", "non-UIA/canvas", "messy visual steps",
                       "desktop_look(include_image=false) + desktop_act first",
                       "single-purpose", "single-step or single-screen", "max_turns=6, max 12",
                       "<=280 chars, no newlines", "sequential desktop_drive calls",
                       "one dialog, tab action, or form section per call",
                       "mega-drives", "step_done", "mid_batch_replan", "skip_step_eval=false",
                       "skip_step_eval=true", "desktop_look / desktop_act", "ignore clicks",
                       "Good (one action per call)",
                       '"Switch to the Reports tab"',
                       '"Click Settings"',
                       '"Type \'draft\' into the Search box"',
                       '"Scroll down to the Billing section"',
                       "Bad (compound — split into sequential calls)",
                       '"Open Settings, scroll to Billing, and click Export"'):
            self.assertIn(phrase, drive["description"])
        instr_desc = properties["instruction"]["description"]
        self.assertIn("Good:", instr_desc)
        self.assertIn('"Click Settings"', instr_desc)
        self.assertIn('"Type \'draft\' into the Search box"', instr_desc)
        self.assertIn("Bad (compound):", instr_desc)
        self.assertIn('"Open Settings, scroll to Billing, and click Export"', instr_desc)

        client = StubDesktopClient(lambda *_: {"ok": True})
        args = {"instruction": "read the table"}
        tools_desktop.call(client, "desktop_drive", args)
        _, path, payload, timeout = client.requests[-1]
        self.assertTrue(path.endswith("/desktop/drive"))
        self.assertEqual(payload, {**args, "max_turns": 6, "include_final_elements": True})
        self.assertNotIn("skip_step_eval", payload)
        self.assertIs(Drive(**payload).skip_step_eval, False)
        self.assertIs(Drive(**payload, read_only=True).skip_step_eval, True)
        self.assertEqual((args, timeout), ({"instruction": "read the table"}, 250))

        explicit = {**args, "max_turns": 12, "read_only": True, "skip_step_eval": False,
                    "include_final_elements": False}
        tools_desktop.call(client, "desktop_drive", explicit)
        self.assertEqual(client.requests[-1][2], explicit)
        self.assertIs(Drive(**client.requests[-1][2]).skip_step_eval, False)

        # Verify MCPServer validation and forwarding through extras(op="desktop_drive", ...).
        output = io.StringIO()
        server = MCPServer(client, output)
        server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "extras", "arguments": {
                "op": "desktop_drive",
                "args": {"instruction": "click Save", "skip_step_eval": True},
            }}})
        response = json.loads(output.getvalue().splitlines()[-1])
        self.assertNotIn("error", response)
        self.assertFalse(response["result"].get("isError"))
        forwarded = client.requests[-1][2]
        self.assertEqual(forwarded, {
            "instruction": "click Save",
            "max_turns": 6,
            "include_final_elements": True,
            "skip_step_eval": True,
        })
        self.assertIs(Drive(**forwarded).skip_step_eval, True)

        # Verify MCPServer rejects >280-char instructions and max_turns > 12 via schema validation.
        for req_id, bad_args in (
            (2, {"instruction": "x" * 281}),
            (3, {"instruction": "click Save", "max_turns": 13}),
        ):
            server.handle({"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": {
                "name": "extras", "arguments": {"op": "desktop_drive", "args": bad_args}}})
            err = json.loads(output.getvalue().splitlines()[-1])
            self.assertTrue(err["result"]["isError"])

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
        self.assertEqual(explicit_result["elements_mode"], "summary")
        self.assertEqual(explicit_result["elements"], [])

        explicit_full = tools_desktop.call(client, "desktop_act", {
            "actions": [{"name": "wait"}], "include_image": True, "include_elements": True})
        self.assertNotIn("_mcp_image", explicit_full)
        self.assertEqual(explicit_full["image_omitted"], cap_message)
        self.assertEqual(explicit_full["file"], {"id": "frame-big"})
        self.assertNotIn("elements_mode", explicit_full)
        self.assertEqual(explicit_full["elements"], _compact(4))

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
        self.assertIn("Primary fast path", act["description"])
        self.assertIn("desktop_look(include_image=false)", act["description"])
        self.assertIn("guard_divergence", act["description"])
        self.assertIn("batch up to 12", act["description"])
        self.assertIn("include_image", act["description"])
        self.assertIn("UIA", act["description"])
        self.assertIn("look_after=false", act["description"])
        self.assertIn("desktop_look(crop=", act["description"])
        self.assertIn("full-screen screenshot", act["description"])
        self.assertIn("click_element", act["description"])
        self.assertIn("wait_for", act["description"])
        self.assertIn("desktop_drive", act["description"])
        self.assertIn("non-UIA/canvas", act["description"])
        self.assertIn("crop", act_props)
        self.assertEqual(act_props["crop"]["required"], ["x", "y", "width", "height"])
        self.assertEqual(act_props["guard_divergence"]["type"], "boolean")
        self.assertIs(act_props["guard_divergence"]["default"], True)
        self.assertIn("unexpected modal", act_props["guard_divergence"]["description"])
        self.assertIn("mid-batch visual checks", act_props["guard_divergence"]["description"])
        self.assertIn("Batch up to 12", act_props["actions"]["description"])
        self.assertIn("false", act_props["look_after"]["description"])
        self.assertIn("UIA", act_props["include_image"]["description"])

        # Verify guard_divergence is omitted by default and forwarded when explicitly set.
        client = StubDesktopClient(lambda *_: {"ok": True})
        tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertNotIn("guard_divergence", client.requests[-1][2])
        tools_desktop.call(client, "desktop_act", {
            "actions": [{"name": "wait"}], "guard_divergence": False})
        self.assertIs(client.requests[-1][2]["guard_divergence"], False)

        find = tools["desktop_find"]
        find_props = find["inputSchema"]["properties"]
        self.assertEqual(find["inputSchema"]["required"], ["query"])
        self.assertEqual(set(find_props), {"query", "role", "exact", "crop", "limit"})
        self.assertIn("(cx, cy)", find["description"])
        self.assertIn("accessibility controls", find["description"])

        for props in (look_props, act_props, find_props):
            self.assertIn("Crop centered on (x, y)", props["crop"]["description"])
            self.assertIn("NOT top-left corner", props["crop"]["description"])
            self.assertIn("x - width/2 .. x + width/2", props["crop"]["description"])
            for axis in ("x", "y"):
                self.assertIn("CENTER", props["crop"]["properties"][axis]["description"])
        for tool in (look, act):
            self.assertIn("(x, y) ", tool["description"])
            self.assertIn("CENTER of the box (NOT", tool["description"])

    def test_tool_list_steers_truncated_uia_to_desktop_find_or_max_elements(self):
        tools = {tool["name"]: tool for tool in tools_desktop.tool_list()}
        for name in ("desktop_look", "desktop_act", "desktop_find"):
            desc = tools[name]["description"]
            with self.subTest(tool=name):
                self.assertIn("elements_truncated", desc)
                self.assertIn("desktop_look(include_image=false, max_elements=250)", desc)
                self.assertIn("250", desc)
                self.assertIn("zero image tokens", desc)
                self.assertIn("cropped screenshot", desc)
        for name in ("desktop_look", "desktop_act"):
            self.assertIn("desktop_find(query=...)", tools[name]["description"])
        find_desc = tools["desktop_find"]["description"]
        self.assertIn("desktop_look/desktop_act snapshot", find_desc)
        self.assertIn("in matches", find_desc)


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


class DesktopMcpDietTests(unittest.TestCase):
    def setUp(self):
        desktop_format.reset_tracker()

    def _page_elements(self, url="https://example.test/page", extra=None, count=10):
        items = [{"role": "Document", "name": "Example App", "value": url, "cx": 640, "cy": 360}]
        items.extend(_uia_elements(count))
        if extra:
            items.extend(extra)
        return items

    def test_user_clicks_watermark_delivers_once_and_resets_per_session(self):
        c1 = {"kind": "click", "x": 100, "y": 200, "ts": 1000.0, "age_s": 0.5}
        c2 = {"kind": "click", "x": 300, "y": 400, "ts": 1002.0, "age_s": 0.1}
        c3 = {"kind": "click", "x": 500, "y": 600, "ts": 1005.0, "age_s": 0.2}
        replies = iter([
            {"session_id": "s1", "ok": True, "user_clicks": [dict(c1), dict(c2)]},
            # Same clicks with updated age_s must be dropped.
            {"session_id": "s1", "ok": True, "user_clicks": [
                {**c1, "age_s": 2.5}, {**c2, "age_s": 2.1}]},
            # New click delivered alone.
            {"session_id": "s1", "ok": True, "user_clicks": [
                {**c1, "age_s": 5.5}, {**c2, "age_s": 5.1}, dict(c3)]},
            # New session_id resets watermark.
            {"session_id": "s2", "ok": True, "user_clicks": [dict(c1)]},
        ])
        client = StubDesktopClient(lambda *_: next(replies))

        first = tools_desktop.call(client, "desktop_look", {})
        self.assertEqual(first["user_clicks"], [c1, c2])

        second = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertNotIn("user_clicks", second)

        third = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertEqual(third["user_clicks"], [c3])

        fourth = tools_desktop.call(client, "desktop_look", {})
        self.assertEqual(fourth["user_clicks"], [c1])

    def test_session_tracker_prunes_to_max_sessions(self):
        formatter = desktop_format.DesktopMcpFormatter()
        for idx in range(desktop_format.MAX_SESSIONS + 4):
            formatter.format({
                "session_id": f"sess-{idx}",
                "user_clicks": [{"x": idx, "y": 1, "ts": float(idx)}],
            })
        self.assertEqual(len(formatter._sessions), desktop_format.MAX_SESSIONS)
        self.assertNotIn("sess-0", formatter._sessions)
        self.assertIn(f"sess-{desktop_format.MAX_SESSIONS + 3}", formatter._sessions)

    def test_executed_and_file_trimming(self):
        full_file = {
            "id": "frame-9",
            "name": "desktop-frame.jpg",
            "content_type": "image/jpeg",
            "url": "/api/media/frame-9/original",
            "slim_url": "/api/media/frame-9/slim",
            "thumb_url": "/api/media/frame-9/thumb",
            "bytes": 123456,
        }
        cases = [
            ("ok_true_drops_executed",
             {"ok": True, "executed": [{"verb": "click"}], "file": dict(full_file)}, False),
            ("ok_false_keeps_executed",
             {"ok": False, "executed": [{"verb": "click"}], "file": dict(full_file)}, True),
            ("paused_keeps_executed",
             {"ok": True, "paused_by_user": True, "executed": [{"verb": "click"}],
              "file": dict(full_file)}, True),
            ("paused_and_failed_keeps_executed",
             {"ok": False, "paused_by_user": True, "executed": [{"verb": "click"}],
              "file": dict(full_file)}, True),
        ]
        for label, payload, keep_executed in cases:
            with self.subTest(case=label):
                client = StubDesktopClient(lambda *_, p=payload: dict(p))
                result = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
                self.assertEqual(result["file"], {"id": "frame-9"})
                self.assertEqual("executed" in result, keep_executed)

    def test_explicit_image_pairing_summarizes_high_signal_without_clobbering_baseline(self):
        alerts = [{"role": "Alert", "name": f"Error {i}", "cx": 10, "cy": 100 + i * 20} for i in range(12)]
        focused = {"role": "Edit", "name": "Email", "cx": 200, "cy": 150, "focused": True}
        elements = self._page_elements(extra=[focused, *alerts], count=8)
        base_reply = lambda: {  # noqa: E731
            "session_id": "s-pair",
            "ok": True,
            "window": {"title": "Browser"},
            "elements": list(elements),
            "image_b64": "QUJD",
            "file": {"id": "f1", "url": "/api/media/f1/original"},
        }
        client = StubDesktopClient(lambda *_: base_reply())

        # 1. Establish baseline via desktop_look (include_image omitted -> full elements + image).
        look_res = tools_desktop.call(client, "desktop_look", {})
        self.assertNotIn("elements_mode", look_res)
        self.assertEqual(len(look_res["elements"]), len(elements))

        # 2. Explicit include_image=True without include_elements=True -> summary mode (<= 10 items).
        summary_res = tools_desktop.call(client, "desktop_act", {
            "actions": [{"name": "wait"}], "include_image": True})
        self.assertEqual(summary_res["elements_mode"], "summary")
        self.assertEqual(summary_res["_mcp_image"], {"data": "QUJD", "mimeType": "image/jpeg"})
        self.assertLessEqual(len(summary_res["elements"]), 10)
        self.assertTrue(any(line.startswith("Document ") for line in summary_res["elements"]))
        self.assertTrue(any("[focused]" in line for line in summary_res["elements"]))
        self.assertTrue(any(line.startswith("Alert ") for line in summary_res["elements"]))

        # 3. Next desktop_act (same page) still diffs cleanly against full baseline from step 1.
        unchanged_res = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertIs(unchanged_res["elements_unchanged"], True)
        self.assertNotIn("elements", unchanged_res)
        self.assertEqual(unchanged_res["image_omitted"], tools_desktop.UIA_IMAGE_OMITTED)
        self.assertNotIn("_mcp_image", unchanged_res)

        # 4. Explicit include_image=True AND include_elements=True bypasses summary mode.
        desktop_format.reset_tracker()
        full_res = tools_desktop.call(client, "desktop_act", {
            "actions": [{"name": "wait"}], "include_image": True, "include_elements": True})
        self.assertNotIn("elements_mode", full_res)
        self.assertEqual(len(full_res["elements"]), len(elements))
        self.assertEqual(full_res["_mcp_image"], {"data": "QUJD", "mimeType": "image/jpeg"})

    def test_uia_diff_unchanged_small_change_navigation_and_auto_omit(self):
        base = self._page_elements(url="https://example.test/home", count=10)
        small_change = self._page_elements(
            url="https://example.test/home",
            extra=[{"role": "Text", "name": "Saved", "cx": 400, "cy": 50}],
            count=10,
        )
        small_change.pop(2)  # remove Button 1 -> 1 added + 1 removed = 2 < int(11 * 0.6) = 6
        url_nav = self._page_elements(url="https://example.test/settings", count=10)
        title_nav = self._page_elements(url="https://example.test/settings", count=10)

        replies = iter([
            {"session_id": "s-diff", "window": {"title": "App"}, "elements": list(base), "image_b64": "QUJD"},
            {"session_id": "s-diff", "ok": True, "window": {"title": "App"}, "elements": list(base),
             "image_b64": "QUJD"},
            {"session_id": "s-diff", "ok": True, "window": {"title": "App"}, "elements": list(small_change),
             "image_b64": "QUJD"},
            {"session_id": "s-diff", "ok": True, "window": {"title": "App"}, "elements": list(url_nav),
             "image_b64": "QUJD"},
            {"session_id": "s-diff", "ok": True, "window": {"title": "Settings"}, "elements": list(title_nav),
             "image_b64": "QUJD"},
            {"session_id": "s-diff", "window": {"title": "Settings"}, "elements": list(title_nav),
             "image_b64": "QUJD"},
        ])
        client = StubDesktopClient(lambda *_: next(replies))

        # 1. desktop_look sets baseline and emits full elements.
        r1 = tools_desktop.call(client, "desktop_look", {})
        self.assertEqual(len(r1["elements"]), 11)
        self.assertNotIn("elements_diff", r1)

        # 2. Identical desktop_act -> elements_unchanged=True AND auto_omit_image still works!
        r2 = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertIs(r2["elements_unchanged"], True)
        self.assertNotIn("elements", r2)
        self.assertEqual(r2["image_omitted"], tools_desktop.UIA_IMAGE_OMITTED)
        self.assertNotIn("_mcp_image", r2)

        # 3. Small change -> elements_diff AND auto_omit_image still works!
        r3 = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertNotIn("elements", r3)
        self.assertEqual(r3["elements_diff"], {
            "added": ['Text "Saved" (400,50)'],
            "removed": ['Button "Button 1" (30,30)'],
        })
        self.assertEqual(r3["image_omitted"], tools_desktop.UIA_IMAGE_OMITTED)
        self.assertNotIn("_mcp_image", r3)

        # 4. Document URL changed (navigation) -> full elements emitted and baseline updated.
        r4 = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertEqual(len(r4["elements"]), 11)
        self.assertNotIn("elements_diff", r4)
        self.assertNotIn("elements_unchanged", r4)

        # 5. Window title changed -> full elements emitted and baseline updated.
        r5 = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertEqual(len(r5["elements"]), 11)
        self.assertNotIn("elements_diff", r5)

        # 6. desktop_look always emits full elements even when unchanged.
        r6 = tools_desktop.call(client, "desktop_look", {})
        self.assertEqual(len(r6["elements"]), 11)
        self.assertNotIn("elements_unchanged", r6)

    def test_large_uia_diff_emits_full_elements_and_updates_baseline(self):
        first = self._page_elements(url="https://example.test/list", count=10)
        replaced = [
            {"role": "Document", "name": "Example App",
             "value": "https://example.test/list", "cx": 640, "cy": 360},
            *[{"role": "Button", "name": f"Item {i}", "cx": 10 + i * 20, "cy": 60} for i in range(10)],
        ]
        replies = iter([
            {"session_id": "s-big", "window": {"title": "App"}, "elements": list(first), "image_b64": "QUJD"},
            {"session_id": "s-big", "ok": True, "window": {"title": "App"}, "elements": list(replaced),
             "image_b64": "QUJD"},
            {"session_id": "s-big", "ok": True, "window": {"title": "App"}, "elements": list(replaced),
             "image_b64": "QUJD"},
        ])
        client = StubDesktopClient(lambda *_: next(replies))

        tools_desktop.call(client, "desktop_look", {})
        big = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertIn("elements", big)
        self.assertNotIn("elements_diff", big)
        self.assertEqual(len(big["elements"]), 11)

        after = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertIs(after["elements_unchanged"], True)

    def test_desktop_look_explicit_include_image_summarizes_without_clobbering_baseline(self):
        focused = {"role": "Edit", "name": "Search", "cx": 150, "cy": 80, "focused": True}
        elements = self._page_elements(extra=[focused], count=6)
        client = StubDesktopClient(lambda *_: {
            "session_id": "s-look-sum", "ok": True, "window": {"title": "App"},
            "elements": list(elements), "image_b64": "QUJD",
        })
        tools_desktop.call(client, "desktop_look", {})
        summary = tools_desktop.call(client, "desktop_look", {"include_image": True})
        self.assertEqual(summary["elements_mode"], "summary")
        self.assertEqual(len(summary["elements"]), 2)
        unchanged = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertIs(unchanged["elements_unchanged"], True)

    def test_cropped_desktop_act_skips_diff_and_preserves_baseline(self):
        full = self._page_elements(count=8)
        cropped = _uia_elements(3)
        replies = iter([
            {"session_id": "s-crop", "window": {"title": "App"}, "elements": list(full), "image_b64": "QUJD"},
            {"session_id": "s-crop", "ok": True, "window": {"title": "App"}, "elements": list(cropped),
             "image_b64": "QUJD"},
            {"session_id": "s-crop", "ok": True, "window": {"title": "App"}, "elements": list(full),
             "image_b64": "QUJD"},
        ])
        client = StubDesktopClient(lambda *_: next(replies))

        tools_desktop.call(client, "desktop_look", {})
        crop_res = tools_desktop.call(client, "desktop_act", {
            "actions": [{"name": "wait"}],
            "crop": {"x": 10, "y": 10, "width": 200, "height": 100},
        })
        self.assertEqual(crop_res["elements"], _compact(3))
        self.assertNotIn("elements_diff", crop_res)

        after_res = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertIs(after_res["elements_unchanged"], True)

    def test_desktop_find_posts_compact_true_directly_and_via_mcp(self):
        reply = {
            "window": {"title": "Browser"},
            "matches": ['Button "Submit" (420,510)'],
            "total_matches": 1,
            "elements_truncated": False,
        }
        client = StubDesktopClient(lambda *_: dict(reply))
        direct = tools_desktop.call(client, "desktop_find", {"query": "Submit", "role": "Button", "limit": 5})
        self.assertEqual(direct, reply)
        method, path, payload, _ = client.requests[-1]
        self.assertEqual((method, path), ("POST", "/api/conversations/home/desktop/find"))
        self.assertEqual(payload, {"query": "Submit", "role": "Button", "limit": 5, "compact": True})

        output = io.StringIO()
        server = MCPServer(client, output)
        server.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {
            "name": "extras", "arguments": {"op": "desktop_find", "args": {"query": "Submit"}}}})
        response = json.loads(output.getvalue().splitlines()[-1])
        self.assertNotIn("error", response)
        self.assertFalse(response["result"].get("isError"))
        self.assertEqual(json.loads(response["result"]["content"][0]["text"]), reply)
        self.assertEqual(client.requests[-1][2], {"query": "Submit", "compact": True})

    def test_oversized_uia_diff_falls_back_to_full_snapshot_within_mcp_budget(self):
        short = [f'Button "B{i}" ({i},1)' for i in range(181)]
        long_a = [f'Edit "OldField_{i:02d}_{"a" * 65}" ({i},20) ="{"v" * 70}"' for i in range(60)]
        long_b = [f'Edit "NewField_{i:02d}_{"b" * 65}" ({i},20) ="{"w" * 70}"' for i in range(60)]
        snap1 = {"session_id": "s-cap", "window": {"title": "App"}, "elements": short + long_a}
        snap2 = {"session_id": "s-cap", "ok": True, "window": {"title": "App"}, "elements": short + long_b}
        snap3 = {"session_id": "s-cap", "ok": True, "window": {"title": "App"}, "elements": short + long_b}
        replies = iter([snap1, snap2, snap3])
        client = StubDesktopClient(lambda *_: dict(next(replies)))
        output = io.StringIO()
        server = MCPServer(client, output)

        for req_id, op, args in (
            (1, "desktop_look", {}),
            (2, "desktop_act", {"actions": [{"name": "wait"}]}),
            (3, "desktop_act", {"actions": [{"name": "wait"}]}),
        ):
            server.handle({"jsonrpc": "2.0", "id": req_id, "method": "tools/call",
                           "params": {"name": "extras", "arguments": {"op": op, "args": args}}})
        lines = [json.loads(line)["result"]["content"][0]["text"] for line in output.getvalue().splitlines()]
        bodies = [json.loads(text) for text in lines]
        self.assertEqual(len(bodies[0]["elements"]), 241)
        self.assertNotIn("elements_diff", bodies[1])
        self.assertEqual(len(bodies[1]["elements"]), 241)
        self.assertIs(bodies[2]["elements_unchanged"], True)

    def test_clicks_without_session_id_reuse_active_grant_watermark(self):
        c1 = {"kind": "click", "x": 10, "y": 20, "ts": 100.0, "age_s": 0.4}
        c2 = {"kind": "click", "x": 30, "y": 40, "ts": 105.0, "age_s": 0.1}
        replies = iter([
            {"session_id": "s-live", "window": {"title": "App"}, "user_clicks": [dict(c1)]},
            {"ok": True, "status": "idle", "user_clicks": [{**c1, "age_s": 1.2}]},
            {"ok": False, "paused_by_user": True, "executed": [{"verb": "click"}],
             "user_clicks": [{**c1, "age_s": 2.0}, dict(c2)]},
            {"session_id": "s-live", "window": {"title": "App"},
             "user_clicks": [{**c1, "age_s": 3.0}, {**c2, "age_s": 1.0}]},
            {"ok": True},
            {"session_id": "s-next", "window": {"title": "App"}, "user_clicks": [dict(c1)]},
        ])
        client = StubDesktopClient(lambda *_: next(replies))

        self.assertEqual(tools_desktop.call(client, "desktop_look", {})["user_clicks"], [c1])
        no_look = tools_desktop.call(
            client, "desktop_act", {"actions": [{"name": "wait"}], "look_after": False})
        self.assertNotIn("user_clicks", no_look)
        paused = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertEqual(paused["user_clicks"], [c2])
        self.assertEqual(paused["executed"], [{"verb": "click"}])
        self.assertNotIn("user_clicks", tools_desktop.call(client, "desktop_look", {}))
        tools_desktop.call(client, "desktop_release", {})
        self.assertEqual(tools_desktop.call(client, "desktop_look", {})["user_clicks"], [c1])

    def test_pending_clicks_before_first_session_id_carry_into_session(self):
        c1 = {"kind": "click", "x": 15, "y": 25, "ts": 200.0, "age_s": 0.2}
        replies = iter([
            {"ok": True, "user_clicks": [dict(c1)]},
            {"ok": True, "user_clicks": [{**c1, "age_s": 1.0}]},
            {"session_id": "s-late", "window": {"title": "App"}, "user_clicks": [{**c1, "age_s": 2.0}]},
        ])
        client = StubDesktopClient(lambda *_: next(replies))
        self.assertEqual(tools_desktop.call(client, "desktop_act", {
            "actions": [{"name": "wait"}], "look_after": False})["user_clicks"], [c1])
        self.assertNotIn("user_clicks", tools_desktop.call(client, "desktop_act", {
            "actions": [{"name": "wait"}], "look_after": False}))
        self.assertNotIn("user_clicks", tools_desktop.call(client, "desktop_look", {}))

    def test_long_urls_with_shared_80_char_prefix_never_report_unchanged(self):
        prefix = "https://example.test/organizations/acme/projects/alpha/deployments/1234567890/"
        url_a = prefix + "logs?tab=build"
        url_b = prefix + "logs?tab=runtime"

        # Pre-compacted strings with a clipped 80-char Document URL fall back to full controls.
        compacted_a = compact_elements(self._page_elements(url=url_a, count=4))
        compacted_b = compact_elements(self._page_elements(url=url_b, count=4))
        self.assertEqual(compacted_a, compacted_b)
        client = StubDesktopClient(lambda *_: {
            "session_id": "s-clip", "ok": True, "window": {"title": "App"}, "elements": list(compacted_a),
        })
        tools_desktop.call(client, "desktop_look", {})
        act_clipped = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertNotIn("elements_unchanged", act_clipped)
        self.assertEqual(act_clipped["elements"], compacted_a)

        # Raw dict elements keep full unclipped URL before compaction: full on URL change, diff on same URL.
        desktop_format.reset_tracker()
        raw_replies = iter([
            {"session_id": "s-raw", "window": {"title": "App"},
             "elements": self._page_elements(url=url_a, count=4)},
            {"session_id": "s-raw", "ok": True, "window": {"title": "App"},
             "elements": self._page_elements(url=url_b, count=4)},
            {"session_id": "s-raw", "ok": True, "window": {"title": "App"},
             "elements": self._page_elements(url=url_b, count=4)},
        ])
        raw_client = StubDesktopClient(lambda *_: next(raw_replies))
        tools_desktop.call(raw_client, "desktop_look", {})
        nav = tools_desktop.call(raw_client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertNotIn("elements_unchanged", nav)
        self.assertEqual(len(nav["elements"]), 5)
        same = tools_desktop.call(raw_client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertIs(same["elements_unchanged"], True)

    def test_cropped_desktop_look_resets_baseline_for_next_uncropped_act(self):
        full = self._page_elements(count=6)
        cropped = _uia_elements(3)
        replies = iter([
            {"session_id": "s-clook", "window": {"title": "App"}, "elements": list(full),
             "image_b64": "QUJD"},
            {"session_id": "s-clook", "window": {"title": "App"}, "elements": list(cropped),
             "image_b64": "QUJD"},
            {"session_id": "s-clook", "ok": True, "window": {"title": "App"}, "elements": list(full),
             "image_b64": "QUJD"},
            {"session_id": "s-clook", "ok": True, "window": {"title": "App"}, "elements": list(full),
             "image_b64": "QUJD"},
            # Cropped summary-mode look leaves baseline untouched.
            {"session_id": "s-clook", "window": {"title": "App"}, "elements": list(cropped),
             "image_b64": "QUJD"},
            {"session_id": "s-clook", "ok": True, "window": {"title": "App"}, "elements": list(full),
             "image_b64": "QUJD"},
        ])
        client = StubDesktopClient(lambda *_: next(replies))

        tools_desktop.call(client, "desktop_look", {})
        crop_look = tools_desktop.call(client, "desktop_look", {
            "crop": {"x": 10, "y": 10, "width": 200, "height": 100}})
        self.assertEqual(crop_look["elements"], _compact(3))

        after_crop = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertNotIn("elements_unchanged", after_crop)
        self.assertEqual(len(after_crop["elements"]), 7)

        unchanged = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertIs(unchanged["elements_unchanged"], True)

        crop_sum = tools_desktop.call(client, "desktop_look", {
            "crop": {"x": 10, "y": 10, "width": 200, "height": 100}, "include_image": True})
        self.assertEqual(crop_sum["elements_mode"], "summary")
        still_unchanged = tools_desktop.call(client, "desktop_act", {"actions": [{"name": "wait"}]})
        self.assertIs(still_unchanged["elements_unchanged"], True)

    def test_budget_snapshot_preserves_bounded_executed_summary_on_large_failed_batch(self):
        steps = [{"verb": "type", "args": {"text": f"step-{i}-" + "x" * 4089}} for i in range(5)]
        click = {"kind": "click", "x": 120, "y": 240, "ts": 500.0, "age_s": 0.1}
        payload = {
            "ok": False,
            "status": "error",
            "summary": "Desktop action failed",
            "executed": list(steps),
            "user_clicks": [click],
            "held": [],
        }
        client = StubDesktopClient(lambda *_: dict(payload))
        result = tools_desktop.call(client, "desktop_act", {
            "actions": [{"name": "type_text", "args": {"text": "a"}}] * 6})
        self.assertIs(result["ok"], False)
        self.assertIs(result["response_truncated"], True)
        self.assertEqual(result["user_clicks"], [click])
        self.assertEqual(len(result["executed"]), 5)
        for idx, entry in enumerate(result["executed"]):
            self.assertEqual(entry["verb"], "type")
            self.assertIs(entry["args_truncated"], True)
            self.assertTrue(entry["args"]["text"].startswith(f"step-{idx}-"))
            self.assertTrue(entry["args"]["text"].endswith("\u2026"))
            self.assertEqual(len(entry["args"]["text"]), 60)
        encoded = json.dumps(json.dumps(result, ensure_ascii=True), ensure_ascii=True)
        self.assertLessEqual(len(encoded), 19_000)

        # Fallback: if even bounded executed entries exceed 19,000 bytes, executed is still dropped.
        huge = {"ok": False, "executed": [{"verb": "click", "args": {"x": i, "y": i}} for i in range(500)]}
        budget_snapshot(huge)
        self.assertNotIn("executed", huge)
        self.assertIs(huge["response_truncated"], True)


if __name__ == "__main__":
    unittest.main()
