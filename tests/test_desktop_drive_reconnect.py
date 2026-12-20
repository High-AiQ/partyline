"""Exercise overlapping helper registrations without timing assumptions."""

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from partyline.screen_hub import ScreenHub
from partyline.screen_protocol import HelperHello
from tests.helper_socket import Pipe


class Reconnect(unittest.IsolatedAsyncioTestCase):
    async def test_stalled_cleanup_cannot_overwrite_newer_connection(self):
        hub = ScreenHub(SimpleNamespace(db=Mock(), sockets={}))
        device = {"id": "desk", "owner_id": 1}
        stalled, resume, hello_read, registered = (asyncio.Event() for _ in range(4))
        older, newer = Pipe(), Pipe()

        async def close(**kwargs):
            if not stalled.is_set():
                stalled.set()
                await resume.wait()

        def hello(raw):
            result = validate(raw)
            if result.device_name == "newer":
                hello_read.set()
            return result

        async def published(current, online):
            if online and current["socket"] is newer.server:
                registered.set()

        async def connect(pipe, name):
            await pipe.helper.send(json.dumps({"type": "hello", "protocol": 1, "device_name": name,
                                               "os": "test", "monitors": [], "helper_version": "1",
                                               "capabilities": ["drive"]}))
            await hub.connect(pipe.server, device)

        hub.devices["desk"] = {**device, "socket": SimpleNamespace(close=close)}
        hub.updates.connected = AsyncMock()
        hub._device_event = published
        validate = HelperHello.model_validate_json
        with patch.object(HelperHello, "model_validate_json", side_effect=hello):
            async with asyncio.timeout(3), asyncio.TaskGroup() as group:
                first = group.create_task(connect(older, "older"))
                await stalled.wait()
                second = group.create_task(connect(newer, "newer"))
                await hello_read.wait()
                self.assertFalse(registered.is_set())
                resume.set()
                await registered.wait()
                session = await hub.drive.connect(1, "Human")
                self.assertIs(session.device["socket"], newer.server)
                self.assertIs(hub.devices["desk"], session.device)
                first.cancel()
                second.cancel()
