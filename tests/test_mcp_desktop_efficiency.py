"""Tests for token-efficient MCP defaults and guidance on desktop_look / desktop_act."""

import io
import json
import unittest

from partyline.mcp import tools_desktop
from partyline.mcp.server import MCPServer
from tests.test_mcp import FakeClient


def _uia_elements(count):
    return [{"name": f"Button {i}", "cx": 10 + i * 20, "cy": 30} for i in range(count)]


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
        self.assertEqual(result["elements"], elements)
        self.assertEqual(result["file"], {"id": "frame-1"})
        self.assertNotIn("include_image", client.requests[-1][2])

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
        self.assertEqual(body["elements"], elements)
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
        self.assertEqual(default_result["elements"], elements)

        explicit_result = tools_desktop.call(client, "desktop_act", {
            "actions": [{"name": "wait"}], "include_image": True})
        self.assertNotIn("_mcp_image", explicit_result)
        self.assertEqual(explicit_result["image_omitted"], cap_message)
        self.assertEqual(explicit_result["file"], {"id": "frame-big"})
        self.assertEqual(explicit_result["elements"], elements)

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


if __name__ == "__main__":
    unittest.main()
