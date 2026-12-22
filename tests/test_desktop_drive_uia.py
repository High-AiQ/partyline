import asyncio
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from partyline import desktop_drive_agent_ops as ops
from partyline.desktop_drive_uia import cancel_uia, request_uia, resolve_uia
from tests.test_desktop_drive_agent_ops import AgentOpsCase, act_body


class UIATests(AgentOpsCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.session.device["capabilities"] = ["drive", "drive_uia"]

    async def test_look_and_crop(self):
        async def send(wire):
            self.assertEqual(wire["crop"], {"x": 50, "y": 25, "width": 40, "height": 30})
            resolve_uia(self.session, {"req_id": wire["req_id"], "ok": True,
                                       "window": {"title": "Example"},
                                       "elements": [{"cx": 20, "cy": 30}], "elements_truncated": False})
        with patch.object(self.session, "_send_raw", side_effect=send):
            out = await ops.look(self.session, None, ops.LookIn(crop=ops.CropBox(
                x=50, y=25, width=40, height=30)))
        self.assertEqual(out["elements"][0]["cx"], 20)
        self.assertIn("image_b64", out)
        self.assertEqual(out["window"]["title"], "Example")

    async def test_timeout_error_and_takeover(self):
        with patch.object(self.session, "_send_raw", AsyncMock()):
            self.assertIn("elements_error", await request_uia(self.session, timeout=0.001))
            task = asyncio.create_task(request_uia(self.session))
            await asyncio.sleep(0)
            self.session.owner = self.session.owner.model_copy()
            resolve_uia(self.session, {"req_id": next(iter(self.session._uia_pending)), "ok": True})
            with self.assertRaises(HTTPException) as caught:
                await task
            self.assertEqual(caught.exception.status_code, 409)
            task = asyncio.create_task(request_uia(self.session))
            await asyncio.sleep(0)
            cancel_uia(self.session)
            with self.assertRaises(HTTPException):
                await task

    async def test_action_and_failure(self):
        self.newer_frame()
        original = self.session._send_raw

        async def send(wire):
            if wire["type"] == "drive_uia_request":
                resolve_uia(self.session, {"req_id": wire["req_id"], "ok": False, "error": "unavailable"})
            else:
                await original(wire)
        with patch.object(self.session, "_send_raw", side_effect=send):
            out = await ops.act(self.session, None, act_body(("wait", {"ms": 1})))
        self.assertEqual(out["elements_error"], "unavailable")
