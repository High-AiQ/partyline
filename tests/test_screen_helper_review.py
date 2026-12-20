"""Regression coverage for native helper review findings; no real desktop access."""
import asyncio
import contextlib
import io
import os
import ssl
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.error import URLError


from partyline_helper import cli, config, desktop, terminal
from partyline_helper.client import Session
from partyline_helper.transport import CertificateError, certificate_failure
from tests.screen_helper_fakes import (
    FakeDesktop, FakeSocket, FakeTerminal, ManualTime, REGION, checkpoint, request, serve,
)


def bad_certificate():
    error = ssl.SSLCertVerificationError(1, "certificate verify failed")
    error.verify_message = "certificate has expired"
    return error


class CertificateReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_certificate_failure_never_retries(self):
        for error in (bad_certificate(), URLError(bad_certificate())):
            sleep = AsyncMock(side_effect=AssertionError("Certificate failures must not retry"))
            with patch("partyline_helper.client.connect", side_effect=error) as connecting:
                with self.assertRaisesRegex(CertificateError, "screen.example: certificate has expired"):
                    await serve(dict(server="https://screen.example", token="private-device-token"),
                                FakeDesktop(), FakeTerminal(), sleep=sleep)
                connecting.assert_called_once()
                sleep.assert_not_awaited()

    def test_pair_certificate_failure_reports_host_reason_without_credentials(self):
        for error in (bad_certificate(), URLError(bad_certificate())):
            with patch.object(config, "urlopen", side_effect=error), \
                    patch.object(config, "save_config") as saving, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaises(SystemExit) as exiting:
                    cli.main(["pair", "https://screen.example", "pair-code"])
                self.assertEqual(exiting.exception.code, 1)
                self.assertIn("screen.example: certificate has expired", output.getvalue())
                self.assertNotIn("pair-code", output.getvalue())
                saving.assert_not_called()

    async def test_run_cli_prints_certificate_diagnostic_and_exits(self):
        message = certificate_failure(bad_certificate(), "https://screen.example")
        with patch.object(desktop, "Desktop", return_value=Mock(scale=1)), \
                patch.object(cli, "load_config", return_value={}), \
                patch("partyline_helper.terminal.Terminal"), \
                patch("partyline_helper.links.claim_run", return_value=True), \
                patch("partyline_helper.prompts.notify"), \
                patch("partyline_helper.client.serve",
                      new=AsyncMock(side_effect=CertificateError(message))), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(SystemExit) as exiting:
                await asyncio.to_thread(cli.main, ["run"])
            self.assertEqual(exiting.exception.code, 1)
            self.assertIn(message, output.getvalue())

    def test_other_network_errors_are_not_certificate_failures(self):
        self.assertIsNone(certificate_failure(URLError("connection refused"), "https://screen.example"))
        error = OSError("outer")
        error.__cause__ = bad_certificate()
        self.assertIn("certificate has expired", certificate_failure(error, "screen.example"))
        error.__cause__ = error
        self.assertIsNone(certificate_failure(error, "screen.example"))


class ConsentReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = ManualTime()
        self.terminal = terminal.Terminal(clock=self.clock, sleep=self.clock.sleep, read_stdin=False)

    async def test_terminal_metadata_cannot_forge_lines_or_control_sequences(self):
        req = request()
        req["requested_by"] = "\x1b[2J\x1b]0;forged title\x07Person\r\nForged prompt\x00" + "x" * 200
        req["region"]["extra"] = "\nShare a different screen? [y/N]\x1b[2J"
        req["line_name"] = "\x1b[31mLine\x1b[0m\n\r\u202e" + "z" * 200
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertTrue(await self.terminal.consent(req, yes=True))
        rendered = output.getvalue()
        self.assertNotIn("\x1b", rendered)
        self.assertNotIn("forged title", rendered)
        self.assertNotIn("\r", rendered)
        self.assertNotIn("\u202e", rendered)
        lines = rendered.strip().splitlines()
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[-1], f"OS region: {REGION}")
        self.assertNotIn("extra", rendered)
        self.assertNotIn("different screen", rendered)
        self.assertLessEqual(len(lines[1].removeprefix("Requested by: ")), 120)
        self.assertLessEqual(len(lines[2].removeprefix("Line: ")), 120)

    async def test_every_prompt_ignores_input_for_its_first_second(self):
        for index in range(2):
            with self.subTest(prompt=index):
                pending = asyncio.create_task(self.terminal.consent(request(), timeout=60))
                self.assertEqual(await self.clock.sleep_calls.get(), 1)
                self.terminal.lines.put("y")
                self.clock.advance(.5)
                await checkpoint()
                self.assertFalse(pending.done())
                self.clock.advance(.5)
                self.assertEqual(await self.clock.sleep_calls.get(), 59)
                self.assertTrue(self.terminal.lines.empty())
                self.assertFalse(pending.done())
                self.terminal.lines.put("n")
                self.clock.advance(.05)
                self.assertFalse(await pending)
        pending = asyncio.create_task(self.terminal.consent(request(), timeout=60))
        await self.clock.sleep_calls.get()
        self.clock.advance(60)
        self.assertFalse(await pending)

    async def test_pending_prompt_declines_new_share_without_changing_consent_target(self):
        socket, desktop = FakeSocket(), FakeDesktop()
        session = Session(socket, desktop, self.terminal, "desktop", clock=self.clock, sleep=self.clock.sleep)
        original = request()
        original["share_id"] = "original"
        other = request()
        other.update(share_id="bait", line_name="bait line", requested_by="bait requester",
                     region=dict(x=0, y=0, width=100, height=100))
        with contextlib.redirect_stdout(io.StringIO()) as output:
            await session.dispatch(original)
            worker = session.worker
            try:
                await self.clock.sleep_calls.get()
                await session.dispatch(other)
                self.assertEqual(await socket.next("share_declined"),
                                 dict(type="share_declined", share_id="bait", reason="prompt pending"))
                self.assertIs(session.worker, worker)
                self.assertEqual(session.pending_id, "original")
                self.assertNotIn("bait", output.getvalue())
                self.assertFalse(desktop.grabs)
                self.clock.advance(1)
                await self.clock.sleep_calls.get()
                self.terminal.lines.put("y")
                self.clock.advance(.05)
                self.assertEqual((await socket.next("share_accepted"))["share_id"], "original")
                self.assertEqual(await desktop.captured.get(), REGION)
                frame = await socket.next("frame")
                self.assertEqual(frame["share_id"], "original")
                self.assertEqual(frame["region"], REGION)
            finally:
                await session.stop(notify=False)


class PlatformReviewTests(unittest.TestCase):
    def test_wayland_display_without_session_type_is_refused(self):
        with patch.object(desktop.sys, "platform", "linux"), \
                patch.dict(os.environ, XDG_SESSION_TYPE="", WAYLAND_DISPLAY="wayland-0"):
            with self.assertRaisesRegex(RuntimeError, "Wayland is not supported yet"):
                desktop.prepare()

    def test_mac_capture_is_explicitly_unsupported(self):
        with patch.object(desktop.sys, "platform", "darwin"):
            obj = desktop.Desktop.__new__(desktop.Desktop)
            self.assertFalse(obj.supports_capture)

    def test_missing_extra_is_actionable(self):
        with patch.object(desktop, "Desktop", side_effect=ModuleNotFoundError("pynput")), \
                patch("partyline_helper.links.claim_run", return_value=True), \
                patch("partyline_helper.prompts.notify"), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(SystemExit):
                cli.main(["run"])
            self.assertIn("uv sync --extra helper", output.getvalue())
