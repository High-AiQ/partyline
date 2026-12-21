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
from partyline_helper.transport import CertificateError, certificate_failure
from tests.screen_helper_fakes import (
    FakeDesktop, FakeTerminal, ManualTime, checkpoint, serve,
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
        name = "\x1b[2J\x1b]0;forged title\x07Person\r\nForged prompt\x00" + "x" * 200
        line = "\x1b[31mLine\x1b[0m\n\r\u202e" + "z" * 200
        rendered = terminal.display_text(name) + terminal.display_text(line)
        self.assertNotIn("\x1b", rendered)
        self.assertNotIn("forged title", rendered)
        self.assertNotIn("\r", rendered)
        self.assertNotIn("\u202e", rendered)
        self.assertNotIn("\n", rendered)
        self.assertEqual(len(rendered), 240)

    async def test_every_prompt_ignores_input_for_its_first_second(self):
        for index in range(2):
            with self.subTest(prompt=index):
                pending = asyncio.create_task(self.terminal.ask("Allow?", timeout=60))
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
        pending = asyncio.create_task(self.terminal.ask("Allow?", timeout=60))
        await self.clock.sleep_calls.get()
        self.clock.advance(60)
        self.assertFalse(await pending)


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
