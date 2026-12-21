"""Native helper protocol tests never access a real screen or pointer."""
import asyncio
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from websockets.asyncio.server import serve as websocket_server
from websockets.http11 import Response
from websockets.datastructures import Headers

from partyline_helper import cli, config, desktop, terminal
from partyline_helper.client import Session
from tests.screen_helper_fakes import (
    FakeDesktop, FakeSocket, FakeTerminal, ManualTime, MONITOR, checkpoint, serve,
)


class ConfigTests(unittest.TestCase):
    def test_pair_permissions_and_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config" / "helper.json"
            response = io.BytesIO(b'{"device_id":"device","token":"secret"}')
            with patch.object(config, "config_path", return_value=path), \
                    patch.object(config, "urlopen", return_value=response) as opening:
                config.pair("https://screen.example", "code", "desktop")
                self.assertEqual(config.load_config()["token"], "secret")
                self.assertEqual(json.loads(opening.call_args.args[0].data)["device_name"], "desktop")
                if os.name != "nt":
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                config.save_config({"token": "replacement"})
                self.assertEqual(config.load_config(), {"token": "replacement"})
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_origins(self):
        self.assertEqual(config.server_url("screen.example"), "https://screen.example")
        self.assertEqual(config.server_url("HTTPS://screen.example/"), "https://screen.example")
        for value in ("ftp://bad", "https://a/x", "https://u:p@a", "https://a?q=1", "https://a#x"):
            with self.assertRaises(ValueError):
                config.server_url(value)
        with self.assertWarns(UserWarning):
            self.assertEqual(config.server_url("http://192.168.1.2/"), "http://192.168.1.2")
        with self.assertRaises(ValueError):
            config.server_url("http://8.8.8.8")

    def test_paths(self):
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": "/custom"}):
            if os.name != "nt":
                self.assertEqual(config.config_path(), Path("/custom/partyline/helper.json"))


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.desktop = FakeDesktop()
        self.terminal = FakeTerminal()
        self.socket = FakeSocket()
        self.clock = ManualTime()
        self.session = Session(self.socket, self.desktop, self.terminal, "desktop",
                               clock=self.clock, sleep=self.clock.sleep)

    async def test_update_information_in_ping_reaches_status(self):
        update = {"available": True, "version": "1.1.0", "url": "https://example.com/setup"}
        await self.session.dispatch({"type": "ping", "helper_update": update})
        self.assertEqual(self.session.status.update, ("1.1.0", update["url"]))
        self.assertEqual(self.socket.sent[-1]["type"], "pong")

    async def test_heartbeat(self):
        heartbeat = asyncio.create_task(self.session.heartbeat())
        self.assertEqual(await self.clock.sleep_calls.get(), 15)
        self.clock.advance(15)
        await self.socket.next("ping")
        self.assertEqual(await self.clock.sleep_calls.get(), 15)
        self.clock.advance(30)
        await heartbeat
        self.assertEqual(self.socket.closed["code"], 1011)
        self.assertEqual([m["type"] for m in self.socket.sent], ["ping"])


class TerminalTests(unittest.IsolatedAsyncioTestCase):
    async def test_accept_decline_timeout(self):
        clock = ManualTime()
        term = terminal.Terminal(clock=clock, sleep=clock.sleep, read_stdin=False)
        with patch("sys.stdin", io.StringIO("y\ns\n")):
            term._read()
        self.assertEqual(await term.read(.1), "y")
        self.assertEqual(await term.read(.1), "s")
        reading = asyncio.create_task(term.read(.1))
        await clock.sleep_calls.get()
        clock.advance(.1)
        self.assertIsNone(await reading)
        for answer in ("y", "n"):
            with patch.object(term, "read", new=AsyncMock(return_value=answer)):
                consenting = asyncio.create_task(term.ask("Allow?"))
                self.assertEqual(await clock.sleep_calls.get(), 1)
                clock.advance(1)
                self.assertEqual(await consenting, answer == "y")
        consenting = asyncio.create_task(term.ask("Allow?", timeout=60))
        await clock.sleep_calls.get()
        clock.advance(60)
        self.assertFalse(await consenting)
        with patch("threading.Thread") as thread:
            terminal.Terminal()
            self.assertTrue(thread.call_args.kwargs["daemon"])


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_pair_hello(self):
        fake_desktop = FakeDesktop()
        fake_desktop.monitors = Mock(return_value=[])
        term = FakeTerminal()
        clock = ManualTime()
        completed = asyncio.Event()

        async def claim(reader, writer):
            head = await reader.readuntil(b"\r\n\r\n")
            if head.startswith(b"GET "):
                # One origin serves HTTP pairing and proxies upgrades to websockets.
                upstream, outgoing = await asyncio.open_connection("127.0.0.1", port)
                outgoing.write(head)
                await outgoing.drain()

                async def relay(source, destination):
                    try:
                        while chunk := await source.read(65536):
                            destination.write(chunk)
                            await destination.drain()
                    finally:
                        destination.close()
                await asyncio.gather(relay(reader, outgoing), relay(upstream, writer))
                return
            self.assertTrue(head.startswith(b"POST /api/screen/pair/claim "))
            length = next(int(line.split(b":")[1]) for line in head.split(b"\r\n")
                          if line.lower().startswith(b"content-length:"))
            body = json.loads(await reader.readexactly(length))
            self.assertEqual(body["code"], "code")
            payload = b'{"device_id":"device","token":"secret"}'
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(payload)).encode() +
                         b"\r\nConnection: close\r\n\r\n" + payload)
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        handler_errors = []
        async def handler(ws):
            try:
                self.assertEqual(ws.request.headers["Authorization"], "Bearer secret")
                hello = json.loads(await ws.recv())
                self.assertEqual(hello["monitors"], [])
                fake_desktop.monitors.assert_not_called()
                self.assertEqual(hello["protocol"], 1)
                self.assertEqual(hello["tools"], 1)
                await ws.send(json.dumps({"type": "ping"}))
                self.assertEqual(json.loads(await ws.recv())["type"], "pong")
                await ws.close(code=4001, reason="revoked")
            except Exception as exc:
                handler_errors.append(exc)
                await ws.close(code=4001, reason="test assertion failed")
            finally:
                completed.set()

        async with websocket_server(handler, "127.0.0.1", 0, ping_interval=None) as server, \
                await asyncio.start_server(claim, "127.0.0.1", 0) as http:
            port = server.sockets[0].getsockname()[1]
            with tempfile.TemporaryDirectory() as tmp, \
                    patch.object(config, "config_path", return_value=Path(tmp)/"c"):
                with self.assertWarns(UserWarning):
                    await asyncio.to_thread(config.pair, f"http://127.0.0.1:{http.sockets[0].getsockname()[1]}",
                                           "code", "desktop")
                paired = config.load_config()
                with self.assertWarns(UserWarning):
                    await serve(paired, fake_desktop, term, clock=clock)
            await completed.wait()
            if handler_errors:
                raise handler_errors[0]

    async def test_handler_assertions_surface_without_waiting_for_a_reconnect(self):
        with patch("partyline_helper.client.TOOLS_VERSION", 0), \
                self.assertRaisesRegex(AssertionError, "0 != 1"):
            await self.test_pair_hello()

    async def test_reconnect_and_revoke(self):
        calls = []

        async def handler(ws):
            calls.append(json.loads(await ws.recv()))
            await ws.close(code=1011 if len(calls) == 1 else 1008)

        async with websocket_server(handler, "127.0.0.1", 0, ping_interval=None) as server:
            port = server.sockets[0].getsockname()[1]
            sleep = AsyncMock()
            with self.assertWarns(UserWarning):
                await serve(dict(server=f"http://127.0.0.1:{port}", token="secret",
                                 device_name="desktop"), FakeDesktop(), FakeTerminal(), sleep=sleep)
            self.assertEqual(len(calls), 2)
            sleep.assert_awaited_once_with(1)

    async def test_http_revoke(self):
        async def reject(connection, req):
            return Response(401, "Unauthorized", Headers(), b"revoked")
        async with websocket_server(lambda ws: None, "127.0.0.1", 0, process_request=reject,
                                    ping_interval=None) as server:
            port = server.sockets[0].getsockname()[1]
            with self.assertWarns(UserWarning):
                await serve(dict(server=f"http://127.0.0.1:{port}", token="secret",
                                 device_name="desktop"), FakeDesktop(), FakeTerminal())


class PlatformTests(unittest.TestCase):
    def test_wayland(self):
        with patch.object(desktop.sys, "platform", "linux"), \
                patch.dict(os.environ, XDG_SESSION_TYPE="wayland"):
            with self.assertRaisesRegex(RuntimeError, "Wayland is not supported yet"):
                desktop.prepare()

    def test_windows_dpi(self):
        windll = Mock()
        windll.user32.SetProcessDpiAwarenessContext.return_value = 0
        with patch.object(desktop.sys, "platform", "win32"), patch.object(desktop.ctypes, "windll", windll,
                                                                         create=True):
            desktop.prepare()
        windll.shcore.SetProcessDpiAwareness.assert_called_once_with(2)

    def test_backend_reports_non_windows_capture_as_unsupported(self):
        mouse = Mock(position=(-1, 2))
        with patch.dict("sys.modules", {"pynput.mouse": SimpleNamespace(Controller=lambda: mouse)}), \
                patch.object(desktop, "prepare"), patch.object(desktop.sys, "platform", "linux"):
            obj = desktop.Desktop()
            self.assertEqual(obj.monitors(), [])
            self.assertFalse(obj.supports_capture)
            self.assertEqual(obj.pointer(), (-1, 2))
            obj.close()

    def test_mac_capture_is_unsupported_without_requesting_screen_access(self):
        with patch.object(desktop.sys, "platform", "darwin"):
            obj = desktop.Desktop.__new__(desktop.Desktop)
            self.assertFalse(obj.supports_capture)
            self.assertEqual(obj.monitors(), [])


class CliTests(unittest.TestCase):
    def test_pair_prints_both_full_run_commands(self):
        out = io.StringIO()
        with patch.object(cli, "pair"), contextlib.redirect_stdout(out):
            cli.main(["pair", "https://screen.example", "code"])
        text = out.getvalue()
        self.assertIn("uvx --from 'partyline[helper] @ git+https://github.com/High-AiQ/partyline.git' "
                      "partyline-helper run", text)
        self.assertIn("uv run --extra helper partyline-helper run", text)
        self.assertIn("Answer y only for requests you approve", text)

    def test_commands(self):
        with patch.object(cli, "pair") as pairing:
            cli.main(["pair", "https://screen.example", "code", "--name", "desk"])
            pairing.assert_called_once_with("https://screen.example", "code", "desk")
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(cli, "config_path", return_value=Path(tmp)/"c"):
            cli.main(["unpair"])
        obj = Mock()
        obj.monitors.return_value = [MONITOR]
        with patch.object(desktop, "Desktop", return_value=obj):
            cli.main(["monitors"])
            obj.close.assert_called_once()
        with patch.object(desktop, "Desktop", side_effect=RuntimeError("Wayland is not supported yet")), \
                patch("partyline_helper.links.claim_run", return_value=True), \
                patch("partyline_helper.prompts.notify"):
            with self.assertRaises(SystemExit):
                cli.main(["run"])
        with patch.object(cli, "pair", side_effect=ValueError("secret")), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            with self.assertRaises(SystemExit):
                cli.main(["pair", "bad", "code"])
            self.assertNotIn("secret", out.getvalue())


class RetinaTests(unittest.TestCase):
    def test_scale_and_mixed_guard(self):
        from partyline_helper.retina import scale_factor
        quartz = Mock()
        quartz.CGGetActiveDisplayList.return_value = (0, [1, 2], 2)
        quartz.CGDisplayBounds.return_value = SimpleNamespace(size=SimpleNamespace(width=100))
        quartz.CGDisplayPixelsWide.return_value = 200
        with patch.dict("sys.modules", Quartz=quartz):
            self.assertEqual(scale_factor(), 2)
            quartz.CGDisplayPixelsWide.side_effect = [100, 200]
            with self.assertRaisesRegex(RuntimeError, "Mixed Retina"):
                scale_factor()
            quartz.CGGetActiveDisplayList.return_value = (1, [], 0)
            with self.assertRaises(RuntimeError):
                scale_factor()

    def test_pynput_retina_vertical_origin(self):
        from partyline_helper.retina import pointer_y_offset
        quartz = Mock()
        quartz.CGDisplayBounds.return_value = SimpleNamespace(size=SimpleNamespace(height=900))
        quartz.CGDisplayPixelsHigh.return_value = 1800
        with patch.dict("sys.modules", Quartz=quartz):
            self.assertEqual(pointer_y_offset(), -900)
        obj = desktop.Desktop.__new__(desktop.Desktop)
        obj.mouse = Mock(position=(100, 1000))
        obj.scale = 2
        obj.pointer_y_offset = -900
        self.assertEqual(obj.pointer(), (200, 200))

    @patch.object(desktop.sys, "platform", "darwin")
    def test_backing_pixel_coordinates(self):
        obj = desktop.Desktop.__new__(desktop.Desktop)
        obj.mouse = Mock(position=(-50, 10))
        obj.scale = 2
        obj.pointer_y_offset = 0
        self.assertEqual(obj.monitors(), [])
        self.assertEqual(obj.pointer(), (-100, 20))


class ExtraHelperTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_cli(self):
        fake = Mock(scale=1)
        with patch.object(desktop, "Desktop", return_value=fake), \
                patch.object(cli, "load_config", return_value={}), \
                patch("partyline_helper.terminal.Terminal"), \
                patch("partyline_helper.links.claim_run", return_value=True), \
                patch("partyline_helper.client.serve", new=AsyncMock()) as serving:
            # CLI owns its own loop, so invoke it outside this test's event loop.
            await asyncio.to_thread(cli.main, ["run"])
            serving.assert_awaited_once()
        with patch.object(desktop, "Desktop", side_effect=KeyboardInterrupt), \
                patch("partyline_helper.links.claim_run", return_value=True):
            cli.main(["run"])

    async def test_invalid_json_and_unknown_command(self):
        async def handler(ws):
            await ws.recv()
            await ws.send("{")
            self.assertEqual(json.loads(await ws.recv())["type"], "error")
            await ws.send(json.dumps(dict(type="unknown", monitor_id=100, request_id="bad")))
            self.assertEqual(json.loads(await ws.recv()),
                             dict(type="error", request_id="bad",
                                  message="unsupported: unknown"))
            await ws.close(code=1008)
        async with websocket_server(handler, "127.0.0.1", 0, ping_interval=None) as server:
            port = server.sockets[0].getsockname()[1]
            with self.assertWarns(UserWarning):
                await serve(dict(server=f"http://127.0.0.1:{port}", token="secret"),
                            FakeDesktop(), FakeTerminal())

    async def test_any_failure_while_handling_a_request_is_answered(self):
        async def handler(ws):
            await ws.recv()
            await ws.send(json.dumps(dict(type="unknown", monitor_id=1, request_id="odd")))
            self.assertEqual(json.loads(await ws.recv()),
                             dict(type="error", request_id="odd",
                                  message="Invalid request; see local terminal"))
            await ws.close(code=1008)
        async with websocket_server(handler, "127.0.0.1", 0, ping_interval=None) as server:
            port = server.sockets[0].getsockname()[1]
            failing = AsyncMock(side_effect=AttributeError("odd"))
            with patch("partyline_helper.client.Session.dispatch", new=failing), \
                    self.assertWarns(UserWarning):
                await serve(dict(server=f"http://127.0.0.1:{port}", token="secret"),
                            FakeDesktop(), FakeTerminal())

    async def test_backoff_caps_without_handshake(self):
        delays = []
        async def sleep(delay):
            delays.append(delay)
            if len(delays) == 9:
                raise asyncio.CancelledError
        with patch("partyline_helper.client.connect", side_effect=OSError), \
                self.assertRaises(asyncio.CancelledError):
            await serve(dict(server="https://screen.example", token="secret"), FakeDesktop(), FakeTerminal(),
                        sleep=sleep)
        self.assertEqual(delays, [1, 2, 4, 8, 16, 32, 60, 60, 60])

    def test_desktop_errors_and_windows_monitor(self):
        obj = desktop.Desktop.__new__(desktop.Desktop)
        rectangle = desktop.wintypes.RECT(0, 0, 100, 100)
        windll = Mock()
        windll.user32.EnumDisplayMonitors.side_effect = lambda _dc, _clip, callback, _data: callback(
            123, None, desktop.ctypes.pointer(rectangle), 0)
        def dpi(handle, kind, dx, dy):
            dx._obj.value = 144
            dy._obj.value = 144
        windll.shcore.GetDpiForMonitor.side_effect = dpi
        with patch.object(desktop.sys, "platform", "win32"), \
                patch.object(desktop.ctypes, "windll", windll, create=True):
            self.assertEqual(obj.monitors()[0], dict(id=1, x=0, y=0, width=100, height=100,
                                                      scale=1.5, primary=True))


    async def test_cancellation_preserves_tool_result_binary_pair(self):
        paused, resume = asyncio.Event(), asyncio.Event()
        class Socket(FakeSocket):
            async def send(self, value):
                await super().send(value)
                if isinstance(value, str) and json.loads(value)["type"] == "tool_result":
                    paused.set()
                    await resume.wait()
        socket = Socket()
        clock, term = ManualTime(), FakeTerminal()
        session = Session(socket, FakeDesktop(), term, "desktop", clock=clock, sleep=clock.sleep)
        sending = asyncio.create_task(session.send("tool_result", binary=[b"image"]))
        await paused.wait()
        sending.cancel()
        await checkpoint()
        resume.set()
        with self.assertRaises(asyncio.CancelledError):
            await sending
        self.assertEqual(socket.sent, [{"type": "tool_result"}, b"image"])
