"""Outbound protocol v1 session, consent lifecycle and reconnect policy."""
import asyncio
import contextlib
import json
import platform
import time

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from .bounds import MAX_MESSAGE_BYTES
from .inputs import Inputs
from .drive_session import Drive, MESSAGES as DRIVE_MESSAGES
from .drive_protocol import decode_binary
from .status import Status
from .updates import Updates, MESSAGES as UPDATE_MESSAGES
from .update_recovery import path as recovery_path
from .tools import MESSAGES as TOOL_MESSAGES, TOOLS_VERSION, Tools
from .transport import CertificateError, certificate_failure
from .version import helper_version
from .session_transport import SessionTransport


class Revoked(Exception):
    """The paired credential is no longer authorized."""


class Session(SessionTransport):
    def __init__(self, socket, desktop, terminal, name,
                 clock=time.monotonic, sleep=asyncio.sleep,
                 inputs=None, status=None):
        self.socket, self.desktop, self.terminal = socket, desktop, terminal
        self.status = status or Status()
        self.name = name
        self.clock, self.sleep = clock, sleep
        self.lock = asyncio.Lock()
        self.last_received = self.clock()
        self.make_inputs = inputs or (lambda desktop: Inputs())
        self.tools = Tools(self)
        self.updates = Updates(self)
        self.drive = Drive(self)

    async def dispatch(self, message):
        kind = message["type"]
        if kind in DRIVE_MESSAGES:
            await self.drive.dispatch(message)
        elif kind in TOOL_MESSAGES:
            await self.tools.dispatch(message)
        elif kind in UPDATE_MESSAGES:
            if kind == "helper_update_paused" and self.updates.installing:
                self.drive.disconnect("Helper updating")
            await self.updates.message(message)
        elif kind not in ("pong", "error"):
            await self.send("error", request_id=message.get("request_id"), message=f"unsupported: {kind}")

    async def heartbeat(self):
        while True:
            # no-poll (c): websocket ping keeps the connection alive through idle proxies
            await self.sleep(min(15, max(0, 45 - (self.clock() - self.last_received))))
            if self.clock() - self.last_received >= 45:
                self.drive.stop("Heartbeat timeout")
                await self.socket.close(code=1011, reason="Heartbeat timeout")
                return
            await self.send("ping")

    async def run(self):
        capabilities = self.drive.open()
        try:
            await self.connected(capabilities)
        finally:
            await self.drive.close()

    async def connected(self, capabilities):
        # Released protocol-1 servers require this list even when no monitors are advertised.
        await self.send("hello", protocol=1, device_name=self.name, os=platform.system(),
                        helper_version=helper_version(), monitors=[],
                        tools=TOOLS_VERSION, update_check=True, capabilities=capabilities,
                        auto_update=self.updates.enabled, update_recovery=recovery_path().exists())
        self.status.set("paired")
        self.status.ready()  # the tray has been up for a while by now
        loop = asyncio.get_running_loop()
        self.status.auto_update_toggle = lambda value: asyncio.run_coroutine_threadsafe(
            self.updates.setting(value), loop)
        heartbeat = asyncio.create_task(self.heartbeat())
        try:
            async for raw in self.socket:
                self.last_received = self.clock()
                message = None
                try:
                    if isinstance(raw, bytes):
                        # Phase 2 media travels upstream only. Never dispatch it as JSON control.
                        decode_binary(raw)
                        continue
                    message = json.loads(raw)
                    await self.dispatch(message)
                except ConnectionClosed:
                    raise
                except Exception as exc:  # whatever fails, the caller must get an answer, not a timeout
                    print(f"Helper request failed: {exc!r}", flush=True)
                    request_id = message.get("request_id") if isinstance(message, dict) else None
                    await self.send("error", request_id=request_id,
                                    message="Invalid request; see local terminal")
        finally:
            self.drive.stop("Disconnected")
            await self.updates.close()
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
            await self.tools.end("disconnected")
            self.status.auto_update_toggle = None
            self.status.set("offline")
        if self.socket.close_code in (1008, 4001, 4003, 4401, 4403):
            raise Revoked


async def serve(config, desktop, terminal, sleep=asyncio.sleep,
                clock=time.monotonic, session_sleep=asyncio.sleep,
                inputs=None, status=None):
    from .config import server_url
    server = server_url(config["server"])
    url = ("wss" if server.startswith("https:") else "ws") + server[server.index(":"):] + "/api/screen/helper"
    delay = 1
    while True:
        session = None
        try:
            async with connect(url, additional_headers={"Authorization": "Bearer " + config["token"]},
                               ping_interval=None, max_size=MAX_MESSAGE_BYTES) as socket:
                connected_at = clock()
                session = Session(socket, desktop, terminal, config.get("device_name", "Desktop"),
                                  clock, session_sleep,
                                  inputs=inputs, status=status)
                session.file_server, session.file_token = server, config["token"]
                await session.run()
                if clock() - connected_at >= 45:
                    delay = 1
        except InvalidStatus as exc:
            if exc.response.status_code in (401, 403):
                print("Device revoked. Pair again to reconnect.", flush=True)
                return
        except Revoked:
            print("Device revoked. Pair again to reconnect.", flush=True)
            return
        except ConnectionClosed as exc:
            if exc.rcvd and exc.rcvd.code in (1008, 4001, 4003, 4401, 4403):
                print("Device revoked. Pair again to reconnect.", flush=True)
                return
        except (OSError, TimeoutError, InvalidHandshake) as exc:
            if message := certificate_failure(exc, server):
                raise CertificateError(message) from None
        print(f"Disconnected. Reconnecting in {delay}s.", flush=True)
        # no-poll (e): reconnect after transport failure; success ends retries
        await sleep(delay)
        delay = min(60, delay * 2)
