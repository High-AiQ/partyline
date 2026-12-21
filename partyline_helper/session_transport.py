"""Serialized helper writes keep frame metadata and bytes together."""
import asyncio
import contextlib
import json

from websockets.exceptions import ConnectionClosed


class SessionTransport:
    async def send_binary(self, packet):
        async with self.lock:
            await self.socket.send(packet)

    async def send(self, message_type, binary=None, **fields):
        """Send one message and its bytes (or a list of byte chunks)."""
        async def write():
            packet = json.dumps(dict(type=message_type, **fields))
            await self.socket.send(packet)
            for chunk in ([] if binary is None else binary if isinstance(binary, list) else [binary]):
                await self.socket.send(chunk)

        async with self.lock:
            if binary is None:
                await write()
                return
            # Cancellation must not insert another message between metadata and bytes.
            writing = asyncio.create_task(write())
            try:
                await asyncio.shield(writing)
            except asyncio.CancelledError:
                try:
                    await asyncio.wait_for(asyncio.shield(writing), 5)
                except (TimeoutError, ConnectionClosed):
                    await self.socket.close()
                    writing.cancel()
                    with contextlib.suppress(asyncio.CancelledError, ConnectionClosed):
                        await writing
                raise
