"""In-memory helper transport for local tool sessions."""
import asyncio
import json

from fastapi import WebSocketDisconnect
from tests.screen_helper_fakes import ManualTime, checkpoint

CLOSED = object()


class SmallStepTime(ManualTime):
    """Sub-second sleeps (watcher, settle, drag) pass at once; heartbeats wait for advance()."""

    async def sleep(self, delay):
        if delay >= 1:
            return await super().sleep(delay)
        self.now = round(self.now + max(0, delay), 9)
        await checkpoint()


class Pipe:
    """An in-memory WebSocket: the hub sees Starlette's API, the helper sees websockets'."""

    def __init__(self):
        self.up, self.down = asyncio.Queue(), asyncio.Queue()
        self.server, self.helper = ServerEnd(self), HelperEnd(self)

    def cut(self):
        self.up.put_nowait(CLOSED)
        self.down.put_nowait(CLOSED)


class ServerEnd:
    def __init__(self, pipe):
        self.pipe = pipe

    async def accept(self):
        pass

    async def receive_text(self):
        item = await self.pipe.up.get()
        if item is CLOSED:
            raise WebSocketDisconnect(1006)
        return item

    receive_bytes = receive_text

    async def receive(self):
        item = await self.pipe.up.get()
        if item is CLOSED:
            return {"type": "websocket.disconnect", "code": 1006}
        field = "bytes" if isinstance(item, bytes) else "text"
        return {"type": "websocket.receive", field: item}

    async def send_json(self, data):
        self.pipe.down.put_nowait(json.dumps(data))

    async def close(self, code=1000, reason=""):
        self.pipe.down.put_nowait(CLOSED)


class HelperEnd:
    close_code = 1000

    def __init__(self, pipe):
        self.pipe = pipe

    async def send(self, value):
        self.pipe.up.put_nowait(value)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.pipe.down.get()
        if item is CLOSED:
            raise StopAsyncIteration
        return item

    async def close(self, code=1000, reason=""):
        self.pipe.up.put_nowait(CLOSED)


async def until(condition, limit=10_000):
    for _ in range(limit):
        if condition():
            return
        await checkpoint()
    raise AssertionError("condition never became true")
