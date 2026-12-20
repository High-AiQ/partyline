"""Helper update coordination and recovery using event fakes."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from partyline_helper.client import Session
from partyline_helper import updates, update_recovery as recovery
from partyline_helper import update_preferences as preferences, update_cleanup as cleanup
from tests.screen_helper_fakes import FakeDesktop, FakeTerminal, FakeSocket


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "helper.json"
        self.patchers = [patch.object(module, "config_path", return_value=self.path) for module in
                         (preferences, recovery, updates.supervisor, cleanup)]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.session = Session(FakeSocket(), FakeDesktop(), FakeTerminal(), "Computer")
        self.session.send = AsyncMock()
        self.session.status.quit = Mock()
        self.session.updates.exit_process = Mock()

    async def asyncTearDown(self):
        if timer := getattr(self.session.updates, "exit_timer", None):
            timer.cancel()
        await self.session.updates.close()

    async def test_update_announces_persists_launches_and_exits_without_waiting_for_idle(self):
        updater = self.session.updates
        updater.enabled = True
        updater.fetch = Mock(return_value=self.root / "setup.exe")
        updater.launch = Mock(return_value="completion-event")
        async def send(kind, **fields):
            if kind == "helper_updating":
                self.assertTrue(updater.installing)
                updater.ack.set_result(True)
        self.session.send.side_effect = send
        with patch.object(self.session, "stop", AsyncMock()) as stop:
            await updater.attempt({"version": "1.7.0", "available": True})
        stop.assert_awaited_once()
        self.session.status.quit.assert_called_once()
        self.assertEqual(json.loads(recovery.path().read_text())["event"],
                         updater.launch.call_args.kwargs["name"])
        self.assertEqual(self.session.send.call_args.args[0], "helper_updating")

    async def test_not_published_and_failed_download_do_not_launch_or_retry(self):
        updater = self.session.updates
        updater.fetch = Mock(return_value=None)
        updater.launch = Mock()
        await updater.attempt({"version": "1.7.0"})
        updater.launch.assert_not_called()
        updater.fetch.side_effect = ValueError("bad checksum")
        await updater.attempt({"version": "1.7.0"})
        self.assertEqual(preferences.read()["failed_update"], "1.7.0")
        self.assertEqual(self.session.send.call_args.args[0], "helper_update_failed")
        updater.enabled = True
        with patch.object(updates.platform, "system", return_value="Windows"):
            updater.offer({"version": "1.7.0"})
        self.assertIsNone(updater.task)

    async def test_enable_setting_is_persisted_and_reported_without_granting_access(self):
        updater = self.session.updates
        await updater.setting(True)
        self.assertTrue(preferences.enabled())
        self.session.send.assert_awaited_with("auto_update_changed", enabled=True)

    async def test_new_helper_restores_then_completes_and_signals_supervisor(self):
        updater = self.session.updates
        updates.save_config({"version": "1.7.0"}, recovery.path())
        data = json.loads(recovery.path().read_text())
        data["event"] = "completion"
        updates.save_config(data, recovery.path())
        async def receive_ack(kind, **fields):
            if kind == "helper_update_restored":
                self.assertIsNotNone(updater.recovered)
        self.session.send.side_effect = receive_ack
        await updater.restore()
        self.session.send.assert_awaited_with("helper_update_restored", grants=[], failed=False)
        with patch.object(updates.supervisor, "signal") as signal:
            updater.finished()
        signal.assert_called_once_with("completion")
        self.assertFalse(recovery.path().exists())

    async def test_failed_installer_old_helper_restores_and_suppresses_failed_version(self):
        updater = self.session.updates
        updates.save_config({"version": "1.7.0"}, recovery.path())
        result = self.root / "updates" / "result.json"
        result.parent.mkdir()
        result.write_text('{"failed":true}')
        await updater.restore()
        self.session.send.assert_awaited_with("helper_update_restored", grants=[], failed=True)
        self.assertEqual(preferences.read()["failed_update"], "1.7.0")
        updater.finished()
        self.assertFalse(result.exists())

    async def test_new_requests_are_paused_locally_before_any_worker_can_start(self):
        self.session.updates.installing = True
        await self.session.dispatch({"type": "start_share", "share_id": "a"})
        self.session.send.assert_awaited_with("share_declined", share_id="a", reason="helper updating")
        self.assertIsNone(self.session.worker)

    async def test_launch_failure_removes_recovery_and_installer_and_clears_update_state(self):
        updater = self.session.updates
        updater.enabled = True
        staged = self.root / "updates" / "staged" / "setup.exe"
        staged.parent.mkdir(parents=True)
        staged.write_bytes(b"installer")
        updater.fetch = Mock(return_value=staged)
        updater.launch = Mock(side_effect=OSError("supervisor not ready"))
        async def send(kind, **fields):
            if kind == "helper_updating":
                updater.ack.set_result(True)
        self.session.send.side_effect = send
        await updater.attempt({"version": "1.7.0"})
        self.assertFalse(recovery.path().exists())
        self.assertFalse(staged.exists())
        self.assertFalse(staged.parent.exists())
        self.assertFalse(updates.Updates(self.session).recovering)
        self.session.status.quit.assert_not_called()
        self.assertEqual(self.session.send.call_args.args[0], "helper_update_failed")

    async def test_transient_download_failure_can_be_tried_on_a_new_release_event(self):
        updater = self.session.updates
        updater.enabled = True
        from urllib.error import HTTPError
        for error in (OSError("temporarily unavailable"),
                      HTTPError("https://example.test/asset", 503, "unavailable", {}, None)):
            updater.fetch = Mock(side_effect=[error, None])
            await updater.attempt({"version": "1.7.0"})
            self.assertNotIn("failed_update", preferences.read())
            with patch.object(updates.platform, "system", return_value="Windows"):
                updater.offer({"version": "1.7.0"})
                await updater.task
            self.assertEqual(updater.fetch.call_count, 2)

    async def test_failed_recovery_persist_does_not_launch_a_supervisor(self):
        updater = self.session.updates
        updater.enabled = True
        updater.fetch = Mock(return_value=self.root / "setup.exe")
        updater.launch = Mock()
        async def send(kind, **fields):
            if kind == "helper_updating":
                updater.ack.set_result(True)
        self.session.send.side_effect = send
        with patch.object(updates, "save_config", side_effect=OSError("cannot persist")):
            await updater.attempt({"version": "1.7.0"})
        updater.launch.assert_not_called()
        self.assertFalse(recovery.path().exists())

    async def test_cancelled_attempt_after_snapshot_does_not_leave_recovery_intent(self):
        updater = self.session.updates
        updater.enabled = True
        updater.fetch = Mock(return_value=self.root / "setup.exe")
        entered = asyncio.Event()
        async def quiet(session):
            entered.set()
            await asyncio.Event().wait()
        async def send(kind, **fields):
            if kind == "helper_updating":
                updater.ack.set_result(True)
        self.session.send.side_effect = send
        with patch.object(self.session, "stop", quiet):
            task = asyncio.create_task(updater.attempt({"version": "1.7.0"}))
            await entered.wait()
            self.assertFalse(recovery.path().exists())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(recovery.path().exists())
        self.assertFalse(updates.Updates(self.session).recovering)

    async def test_cancelled_download_discards_a_late_verified_installer(self):
        import threading
        updater = self.session.updates
        entered, cleaned = asyncio.Event(), asyncio.Event()
        release = threading.Event()
        staged = self.root / "updates" / "late" / "setup.exe"
        staged.parent.mkdir(parents=True)
        staged.write_bytes(b"installer")
        loop = asyncio.get_running_loop()
        def fetch(*args):
            loop.call_soon_threadsafe(entered.set)
            release.wait()
            return staged
        original = updates.remove_installer
        def remove(path):
            original(path)
            if path is not None:
                loop.call_soon_threadsafe(cleaned.set)
        updater.fetch = fetch
        with patch.object(updates, "remove_installer", remove):
            task = asyncio.create_task(updater.download({"version": "1.7.0"}))
            try:
                await entered.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                release.set()
            await cleaned.wait()
        self.assertFalse(staged.exists())
