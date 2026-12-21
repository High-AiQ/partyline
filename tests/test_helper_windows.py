"""Windows installer support, tested on Linux with fakes: foreground, stop, tray, status, frozen launch."""
import asyncio
import contextlib
import io
import json
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from websockets.asyncio.server import serve as websocket_server

from partyline_helper import cli, install_windows, launch, links, runtime, stopping, tray, version
from partyline_helper.status import Status
from tests.screen_helper_fakes import FakeDesktop, FakeTerminal, serve


class FakeLock:
    """`holders` is consumed per `.holder()` call, so a test scripts how the helper goes away."""
    holders = []

    def __init__(self, name):
        pass

    def holder(self):
        return FakeLock.holders.pop(0) if len(FakeLock.holders) > 1 else FakeLock.holders[0]


class StopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "run.stop"
        self.naps, self.kills = [], []
        self.wait = patch.object(stopping, "wait_pid", return_value=True).start()
        self.addCleanup(patch.stopall)

    def stop(self, holders):
        FakeLock.holders = holders
        return stopping.stop_helper(FakeLock, lambda pid, sig: self.kills.append((pid, sig)),
                                    self.path)

    def test_nothing_running_is_fine_and_clears_a_stale_request(self):
        self.path.write_text("stop")
        self.assertEqual(self.stop([None]), (True, "The helper is not running."))
        self.assertFalse(self.path.exists())

    def test_a_helper_that_obeys_the_stop_file_is_not_killed(self):
        stopped, text = self.stop([4242, 4242, None])
        self.assertTrue(stopped)
        self.assertIn("4242", text)
        self.assertEqual(self.kills, [])
        self.assertEqual(self.path.read_text(), "stop")  # the helper deletes it as it exits
        self.assertEqual(self.naps, [])
        self.wait.assert_called_once_with(4242, timeout=5)

    def test_an_old_helper_that_ignores_the_file_is_ended_by_pid(self):
        self.wait.side_effect = [False, True]
        stopped, text = self.stop([4242])
        self.assertTrue(stopped)
        self.assertIn("ending the process", text)
        self.assertEqual(self.kills, [(4242, signal.SIGTERM)])
        self.assertFalse(self.path.exists())  # nobody will read it now

    def test_a_helper_that_survives_everything_is_reported(self):
        self.wait.return_value = False
        stopped, text = self.stop([4242])
        self.assertFalse(stopped)
        self.assertIn("Task Manager", text)

    def test_a_kill_that_is_denied_is_not_fatal(self):
        self.wait.return_value = False
        FakeLock.holders = [4242]

        def deny(pid, sig):
            raise PermissionError
        self.assertFalse(stopping.stop_helper(FakeLock, deny, self.path)[0])


class WatchStopTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_stop_file_cancels_the_helper_and_is_consumed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, cancelled = Path(tmp) / "run.stop", []
            entered, created = asyncio.Event(), asyncio.Event()

            class Events:
                def __init__(self, *args):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    pass

                async def wait(self):
                    entered.set()
                    await created.wait()

            with patch.object(stopping, 'FileEvents', Events):
                watching = asyncio.create_task(stopping.watch_stop(lambda: cancelled.append(1), path))
                await entered.wait()
                self.assertEqual(cancelled, [])
                path.write_text("stop")
                created.set()
                await watching
            self.assertEqual(cancelled, [1])
            self.assertFalse(path.exists())


class GuardedTests(unittest.IsolatedAsyncioTestCase):
    async def never_ends(self):
        await asyncio.Event().wait()

    async def test_a_stop_request_ends_the_helper_cleanly(self):
        status, out = Status(), io.StringIO()

        async def watch(cancel):
            cancel()
        with contextlib.redirect_stdout(out):
            await runtime.guarded(self.never_ends(), status, watch)
        self.assertIn("Helper stopped.", out.getvalue())

    async def test_the_tray_quit_cancels_from_another_thread(self):
        status = Status()
        quitting = asyncio.Event()

        async def watch(cancel):
            await quitting.wait()
        task = asyncio.create_task(runtime.guarded(self.never_ends(), status, watch))
        while status.quit is None:
            await asyncio.sleep(0)
        with contextlib.redirect_stdout(io.StringIO()):
            await asyncio.to_thread(status.request_quit)
            await task

    async def test_ctrl_c_still_propagates(self):
        status = Status()

        async def watch(cancel):
            await asyncio.Event().wait()
        task = asyncio.create_task(runtime.guarded(self.never_ends(), status, watch))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task


class RuntimeHelperTests(unittest.TestCase):
    def test_failures_become_dialogs_only_without_a_terminal(self):
        told = []
        with contextlib.redirect_stdout(io.StringIO()) as out:
            runtime.fail("broken", lambda: True, lambda *a: told.append(a))
            self.assertEqual(told, [])
            runtime.fail("broken", lambda: False, lambda *a: told.append(a))
        self.assertEqual(told, [("Partyline Helper", "broken")])
        self.assertIn("broken", out.getvalue())

    def test_the_tray_is_on_by_default_on_windows_only(self):
        self.assertTrue(runtime.tray_wanted(False, windows=True))
        self.assertFalse(runtime.tray_wanted(True, windows=True))
        self.assertFalse(runtime.tray_wanted(False, windows=False))
        self.assertEqual(runtime.tray_wanted(False), os.name == "nt")

    def test_start_explains_an_unpaired_or_running_helper_and_otherwise_just_starts(self):
        told = []
        tell = lambda title, text: told.append(text)  # noqa: E731
        runtime.start_helper(lambda: False, Mock(), tell)
        self.assertIn("not paired yet", told[-1])
        self.assertEqual(runtime.start_helper(lambda: True, lambda: "The helper is already running (pid 1).",
                                              tell), "The helper is already running (pid 1).")
        self.assertIn("system tray", told[-1])
        count = len(told)
        runtime.start_helper(lambda: True, lambda: "Started the helper in the background.", tell)
        self.assertEqual(len(told), count)


class FakeIcon:
    instances = []

    def __init__(self, name, image, title, menu):
        self.name, self.icon, self.title, self.menu = name, image, title, menu
        self.notified, self.updates, self.running, self.stopped = [], 0, False, False
        FakeIcon.instances.append(self)

    def run_detached(self, setup=None):
        self.running = True
        if setup:
            setup(self)

    def update_menu(self):
        self.updates += 1

    def notify(self, text, title):
        self.notified.append((text, title))

    def stop(self):
        self.stopped = True


FAKE_BACKEND = SimpleNamespace(Icon=FakeIcon, Menu=lambda *items: list(items),
                               MenuItem=lambda text, action, enabled=True, **kwargs: SimpleNamespace(
                                   text=text, action=action, enabled=enabled, **kwargs))


class TrayTests(unittest.TestCase):
    def test_icon_follows_status_and_menu_acts_through_callbacks(self):
        status, FakeIcon.instances, ended = Status(), [], []
        shown = tray.start_tray(status, FAKE_BACKEND)
        icon = FakeIcon.instances[0]
        self.assertTrue(icon.running)
        label, end_tools, end_checks = icon.menu[:3]
        quit_item = next(item for item in icon.menu if item.text == "Quit Partyline Helper")
        self.assertEqual(end_tools.text, "End agent session")
        self.assertFalse(end_tools.enabled(None))
        self.assertEqual(end_checks.text, "Stop render checks")
        self.assertFalse(end_checks.enabled(None))
        status.checks_active, status.stop_checks = True, lambda: ended.append("checks")
        self.assertTrue(end_checks.enabled(None))
        end_checks.action()
        status.checks_active = False
        self.assertEqual(ended, ["checks"])
        ended.clear()
        status.tools_active, status.stop_tools = True, lambda: ended.append(1)
        self.assertTrue(end_tools.enabled(None))
        end_tools.action()
        status.tools_active = False
        self.assertEqual(ended, [1])
        self.assertEqual(label.text(None), "Not connected to Partyline")
        quits = []
        status.quit = lambda: quits.append(1)
        status.set("paired")
        self.assertEqual(label.text(None), "Paired with Partyline")
        self.assertIn("Paired", icon.title)
        quit_item.action()
        self.assertEqual(quits, [1])
        self.assertEqual(icon.updates, 2)
        status.attention("Answer me")
        self.assertEqual(icon.notified, [("Answer me", "Partyline Helper")])
        shown.stop()
        self.assertTrue(icon.stopped)
        shown.stop()  # idempotent

    def test_each_state_has_its_own_colour_and_a_tray_that_cannot_start_is_none(self):
        pixels = {state: tray.draw_icon(state).getpixel((32, 32)) for state in tray.COLORS}
        self.assertEqual(len(set(pixels.values())), len(tray.COLORS))

        def broken(*a, **k):
            raise RuntimeError("no tray on this desktop")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(tray.start_tray(Status(), SimpleNamespace(Icon=broken)))

    def test_draw_icon_renders_distinct_circular_emblems_at_tray_sizes(self):
        states = ("offline", "paired", "tools")
        self.assertEqual(
            tray.COLORS,
            {"offline": (128, 128, 128), "paired": (46, 160, 67), "tools": (130, 80, 220)},
        )
        for size in (16, 32, 64):
            renders = {}
            for state in states:
                image = tray.draw_icon(state, size=size)
                self.assertEqual(image.mode, "RGBA")
                self.assertEqual(image.size, (size, size))
                for corner in ((0, 0), (size - 1, 0), (0, size - 1), (size - 1, size - 1)):
                    self.assertEqual(image.getpixel(corner)[3], 0)
                mid = size // 2
                center_box = [
                    image.getpixel((x, y))
                    for x in range(mid - size // 4, mid + size // 4)
                    for y in range(mid - size // 4, mid + size // 4)
                ]
                self.assertTrue(all(px[3] > 240 for px in center_box))
                self.assertGreater(len(set(center_box)), 4)
                renders[state] = image.tobytes()
            self.assertEqual(len(set(renders.values())), len(states))

    def test_broken_listeners_never_break_the_session(self):
        status = Status()
        status.listeners.append(Mock(side_effect=RuntimeError))
        status.attention_listeners.append(Mock(side_effect=RuntimeError))
        status.set("paired")
        status.attention("x")
        status.request_quit()

    def test_icon_methods_fail_soft(self):
        status = Status()
        shown = tray.Tray(status, FAKE_BACKEND)
        shown.refresh("paired")  # not started
        shown.notify("x")
        shown.start()
        shown.icon.notify = Mock(side_effect=RuntimeError)
        shown.icon.stop = Mock(side_effect=RuntimeError)
        with contextlib.redirect_stdout(io.StringIO()):
            shown.notify("x")
            shown.stop()


class Win32LikeIcon(FakeIcon):
    """pystray's win32 Icon: a settable menu that is turned into a native menu only when update_menu
    runs (so it is a snapshot), and a tooltip of at most 128 characters that raises when longer, after
    pystray has already stored it."""

    def __init__(self, name, image, title, menu):
        self._menu, self._title, self.native, self.updates = None, title, [], 0
        super().__init__(name, image, title, menu)

    @property
    def menu(self):
        return self._menu

    @menu.setter
    def menu(self, value):
        self._menu = value
        self.update_menu()

    @property
    def title(self):
        return self._title

    @title.setter
    def title(self, value):
        if value != self._title:
            self._title = value
            if len(value.encode("utf-16-le")) // 2 > 128:
                raise ValueError("string too long (maximum length 128)")

    def update_menu(self):
        super().update_menu()
        self.native = list(self._menu or [])

    def clicked(self, text):
        entry = next(item for item in self.native if str(item.text) == text)
        return entry.action[0].action() if isinstance(entry.action, list) else entry.action()


class TrayFailureTests(unittest.TestCase):
    def start(self):
        status = Status()
        shown = tray.start_tray(status, SimpleNamespace(Icon=Win32LikeIcon, Menu=FAKE_BACKEND.Menu,
                                                         MenuItem=FAKE_BACKEND.MenuItem))
        return status, shown

    def test_a_failing_tray_step_is_logged_once_and_does_not_skip_the_others(self):
        status, shown = self.start()
        printed = io.StringIO()
        shown.icon.update_menu = Mock(side_effect=RuntimeError("no menu"))
        with contextlib.redirect_stdout(printed):
            status.changed()
            status.changed()
        self.assertEqual(1, printed.getvalue().count("Tray menu update failed"))
        self.assertEqual(shown.icon.icon.getpixel((32, 32)), tray.draw_icon("offline").getpixel((32, 32)))

    def test_the_tooltip_is_cut_in_utf16_units_without_splitting_an_emoji(self):
        self.assertEqual(tray.tooltip("short"), "short")
        for text in ("x" * 300, "Partyline Helper: " + "😀" * 120, "é" * 127 + "😀"):
            cut = tray.tooltip(text)
            self.assertLessEqual(tray.units(cut), 127)
            self.assertTrue(cut.endswith("…"))
            cut.encode("utf-16-le")  # a split surrogate pair would not encode
    def test_start_and_stop_failures_are_logged_and_never_end_the_helper(self):
        class Broken(FakeIcon):
            def run_detached(self, setup=None):
                raise RuntimeError("no shell")
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertIsNone(tray.start_tray(Status(), SimpleNamespace(
                Icon=Broken, Menu=FAKE_BACKEND.Menu, MenuItem=FAKE_BACKEND.MenuItem)))
            status, shown = self.start()
            shown.icon.stop = Mock(side_effect=RuntimeError("hung"))
            shown.stop()
            shown.stop()
        self.assertIn("Tray start failed", printed.getvalue())
        self.assertIn("no shell", printed.getvalue())
        self.assertEqual(1, printed.getvalue().count("Tray stop update failed"))


class StartupRaceTests(unittest.TestCase):
    """Greg's Windows 11 report: the helper paired but the tray stayed grey.

    A session thread calls `status.set("paired")` while the tray is still starting. These tests race it
    deliberately, with a fake pystray backend and an in-memory Status; no real time passes.
    """

    def backend(self, icon_type):
        return SimpleNamespace(Icon=icon_type, Menu=lambda *items: list(items),
                               MenuItem=lambda text, action, enabled=True, **kwargs: SimpleNamespace(
                                   text=text, action=action, enabled=enabled, **kwargs))

    def assert_paired(self, icon):
        self.assertEqual(icon.icon.getpixel((32, 32)), tray.draw_icon("paired").getpixel((32, 32)))
        self.assertEqual(icon.title, "Partyline Helper: Paired with Partyline")

    def test_pairing_while_the_icon_is_built_is_not_lost(self):
        status = Status()
        FakeIcon.instances = []

        class PairingIcon(FakeIcon):
            """The session pairs after the icon read its state but before the listener was listening."""

            def __init__(self, *args):
                super().__init__(*args)
                status.set("paired")

        shown = tray.start_tray(status, self.backend(PairingIcon))
        self.assertIsNotNone(shown)
        self.assert_paired(FakeIcon.instances[-1])

    def test_an_update_dropped_before_run_detached_is_redrawn(self):
        status = Status()
        FakeIcon.instances = []

        class NotReadyIcon(FakeIcon):
            """pystray on Windows drops icon and title updates until run_detached has set up the tray."""

            def __init__(self, *args):
                super().__init__(*args)
                self.ready = False

            def __setattr__(self, name, value):
                if (name in ("icon", "title") and "ready" in self.__dict__
                        and not self.ready):
                    return
                super().__setattr__(name, value)

            def run_detached(self, setup=None):
                status.set("paired")  # pairs just before pystray is ready: this redraw is dropped
                self.ready = True
                super().run_detached(setup)

        shown = tray.start_tray(status, self.backend(NotReadyIcon))
        self.assertIsNotNone(shown)
        self.assert_paired(FakeIcon.instances[-1])

    def test_a_pairing_while_the_icon_is_being_shown_is_drawn_once_it_is_visible(self):
        status = Status()
        FakeIcon.instances = []

        class ShowingIcon(FakeIcon):
            """pystray on Windows: showing adds the handle built from the image at that moment, a pairing
            can land inside that window, and only a visible icon redraws on an image change."""

            def __init__(self, *args):
                self.shown, self.image, self.drawn, self.setup = False, None, None, None
                super().__init__(*args)

            icon = property(lambda self: self.image, lambda self, image: self.set_image(image))

            def set_image(self, image):
                self.image = image
                if self.shown:
                    self.drawn = image

            visible = property(lambda self: self.shown, lambda self, value: self.show())

            def show(self):
                self.drawn = self.image
                status.set("paired")  # stored but not drawn: the icon is not visible yet
                self.shown = True

            def run_detached(self, setup=None):
                self.setup = setup  # pystray runs it on its own thread, later

        shown = tray.start_tray(status, self.backend(ShowingIcon))
        icon = FakeIcon.instances[-1]
        status.set("tools")  # between construction and setup
        self.assertIsNone(icon.drawn)
        icon.setup(icon)
        colour = lambda image: image.getpixel((32, 32))  # noqa: E731
        self.assertEqual(colour(icon.drawn), colour(tray.draw_icon("paired")))
        shown.refresh("offline")  # a stale argument: the latest state wins
        self.assertEqual(colour(icon.drawn), colour(tray.draw_icon("paired")))

    def test_the_normal_ordering_still_pairs_the_icon(self):
        status = Status()
        FakeIcon.instances = []
        shown = tray.start_tray(status, self.backend(FakeIcon))
        self.assertEqual(FakeIcon.instances[-1].icon.getpixel((32, 32)),
                         tray.draw_icon("offline").getpixel((32, 32)))
        status.set("paired")
        self.assert_paired(FakeIcon.instances[-1])
        self.assertEqual(shown.status.state, "paired")


class VersionTests(unittest.TestCase):
    def test_version_and_cli_use_helper_version(self):
        from partyline_helper import __version__
        self.assertEqual(version.helper_version(), __version__)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            cli.main(["version"])
        self.assertEqual(out.getvalue().strip(), __version__)

    def test_update_tray_item_and_notification(self):
        status = Status()
        shown = tray.Tray(status, FAKE_BACKEND)
        notices = []
        status.attention_listeners.append(notices.append)
        update = {"available": True, "version": "1.2.0", "url": "https://example.com/setup"}
        status.set_update(update)
        status.set_update(update)
        item = next(item for item in shown.menu() if item.text == "Update available (1.2.0)")
        with patch.object(tray.platform, "system", return_value="Windows"), \
                patch.object(tray.webbrowser, "open") as open_url:
            item.action()
        open_url.assert_called_once_with(update["url"])
        self.assertEqual(len(notices), 1)
        with patch.object(tray.platform, "system", return_value="Linux"), \
                patch.object(shown, "notify") as notify, contextlib.redirect_stdout(io.StringIO()):
            item.action()
        self.assertIn("install command", notify.call_args.args[0])
        status.set_update({"available": False})
        self.assertIsNone(status.update)
        with patch.object(tray.webbrowser, "open") as open_url:
            item.action()
        open_url.assert_not_called()


class SessionStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_hello_reports_the_version_and_status_follows_the_connection(self):
        status, states, hello = Status(), [], []
        status.listeners.append(states.append)
        terminal = FakeTerminal()
        done = asyncio.Event()

        async def handler(ws):
            hello.append(json.loads(await ws.recv()))
            await ws.close(code=4001, reason="revoked")
            done.set()
        async with websocket_server(handler, "127.0.0.1", 0, ping_interval=None) as server:
            port = server.sockets[0].getsockname()[1]
            with self.assertWarns(UserWarning), patch.object(version, "__version__", "7.8.9"), \
                    contextlib.redirect_stdout(io.StringIO()):
                await serve(dict(server=f"http://127.0.0.1:{port}", token="t"), FakeDesktop(), terminal,
                            status=status)
            await done.wait()
        self.assertEqual(hello[0]["helper_version"], "7.8.9")
        self.assertEqual(states, ["paired", "offline"])

class FrozenLaunchTests(unittest.TestCase):
    def test_a_frozen_exe_launches_itself_and_is_never_ephemeral(self):
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", "C:/H/PH.exe"):
            self.assertEqual(launch.current_launch(), ["C:/H/PH.exe"])
            self.assertFalse(launch.is_ephemeral(prefix="/tmp/x", temp="/tmp"))
            self.assertEqual(launch.resolve_launch()[0], ["C:/H/PH.exe"])

    def test_the_installer_registers_the_frozen_exe_for_links_and_login(self):
        values = {}

        class Registry:
            def set(self, path, name, value):
                values[(path, name)] = value
        exe = r"C:\Users\me\AppData\Local\Programs\Partyline Helper\PartylineHelper.exe"
        install_windows.install(Registry(), [exe], Path(r"C:\log.txt"))
        opener = values[(install_windows.PROTOCOL + r"\shell\open\command", "")]
        self.assertEqual(opener, f'"{exe}" open -- "%1"')  # the space in the path is quoted
        runner = values[(install_windows.RUN_KEY, install_windows.RUN_NAME)]
        self.assertTrue(runner.startswith(f'"{exe}" run --log '))
        self.assertNotIn("python", runner.lower())


class SelfCheckTests(unittest.TestCase):
    def test_reports_each_module_that_fails_to_import(self):
        def load(name):
            if name == "pystray":
                raise ImportError("No module named pystray")
        problems = runtime.selfcheck(("os", "pystray"), load)
        self.assertEqual([p for p in problems if p.startswith("pystray")],
                         ["pystray: ImportError: No module named pystray"])
        self.assertFalse([p for p in problems if p.startswith("os")])

    def test_tcl_and_webp_failures_are_reported(self):
        fake = SimpleNamespace(Tcl=lambda: (_ for _ in ()).throw(RuntimeError("no tcl")))
        with patch.dict(sys.modules, {"tkinter": fake}):
            self.assertIn("tkinter: RuntimeError: no tcl", runtime.selfcheck((), lambda n: None))
        from PIL import features
        with patch.dict(sys.modules, {"tkinter": SimpleNamespace(Tcl=lambda: Mock())}), \
                patch.object(features, "check", return_value=False):
            self.assertEqual(runtime.selfcheck((), lambda n: None), ["Pillow was built without WebP"])
        with patch.dict(sys.modules, {"tkinter": SimpleNamespace(Tcl=lambda: Mock())}), \
                patch.object(features, "check", side_effect=RuntimeError("no pillow")):
            self.assertEqual(runtime.selfcheck((), lambda n: None), ["Pillow: RuntimeError: no pillow"])

    def test_windows_selfcheck_checks_shortcut_module_win32com_and_shell(self):
        self.assertIn("win32com.client", runtime.WINDOWS_CHECKED)
        self.assertIn("partyline_helper.windows_shortcut", runtime.WINDOWS_CHECKED)
        loaded = []
        with patch.dict(sys.modules, {"tkinter": SimpleNamespace(Tcl=lambda: Mock())}), \
                patch("PIL.features.check", return_value=True), \
                patch("partyline_helper.windows_shortcut.shell", return_value=Mock()) as make_shell:
            self.assertEqual(runtime.selfcheck(load=loaded.append, windows=True), [])
        self.assertIn("win32com.client", loaded)
        self.assertIn("partyline_helper.windows_shortcut", loaded)
        make_shell.assert_called_once_with()
        with patch.dict(sys.modules, {"tkinter": SimpleNamespace(Tcl=lambda: Mock())}), \
                patch("PIL.features.check", return_value=True), \
                patch("partyline_helper.windows_shortcut.shell", side_effect=RuntimeError("no com")):
            self.assertEqual(runtime.selfcheck(load=lambda n: None, windows=True),
                             ["windows_shortcut.shell: RuntimeError: no com"])

    def test_cli_exit_status_follows_the_problems(self):
        for problems, code, text in (([], 0, "OK"), (["x: broken"], 1, "x: broken")):
            with patch("partyline_helper.runtime.selfcheck", return_value=problems), \
                    contextlib.redirect_stdout(io.StringIO()) as out, \
                    self.assertRaises(SystemExit) as leaving:
                cli.main(["selfcheck"])
            self.assertEqual((leaving.exception.code, out.getvalue().strip()), (code, text))


class CliWindowsCommandsTests(unittest.TestCase):
    def test_stop_prints_the_outcome(self):
        with patch.object(links, "stop_helper", return_value=(True, "Stopped the helper (pid 1).")), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            cli.main(["stop"])
        self.assertEqual(out.getvalue().strip(), "Stopped the helper (pid 1).")

    def test_a_failed_stop_exits_nonzero_and_says_why(self):
        stuck = (False, "The helper (pid 7) did not stop; end it in Task Manager.")
        with patch.object(links, "stop_helper", return_value=stuck), \
                patch("partyline_helper.prompts.notify") as told, \
                patch("partyline_helper.prompts.interactive", return_value=False), \
                contextlib.redirect_stdout(io.StringIO()), \
                self.assertRaises(SystemExit) as leaving:
            cli.main(["stop"])
        self.assertEqual(leaving.exception.code, 1)
        told.assert_called_once_with("Partyline Helper", stuck[1])  # a dialog without a terminal

    def test_a_restart_never_starts_a_second_helper_beside_one_that_will_not_stop(self):
        spawned = []
        with self.assertRaisesRegex(RuntimeError, "did not stop"):
            links.ensure_running(True, spawn=spawned.append, stop=lambda: (False, "it did not stop"),
                                 launch=lambda: ["x"],
                                 lock=lambda name: SimpleNamespace(holder=lambda: 9))
        self.assertEqual(spawned, [])

    def test_no_command_starts_the_helper(self):
        with patch("partyline_helper.runtime.start_helper", return_value="Started.") as starting, \
                contextlib.redirect_stdout(io.StringIO()):
            cli.main([])
        starting.assert_called_once_with(links.paired, links.ensure_running)

    def test_paired_follows_the_credentials(self):
        with patch.object(links, "load_config", return_value={}):
            self.assertTrue(links.paired())
        with patch.object(links, "load_config", side_effect=FileNotFoundError):
            self.assertFalse(links.paired())

    def test_the_hidden_dialog_command_exits_with_the_dialog_answer(self):
        with patch("partyline_helper.dialog_proc.main", return_value=0) as dialog, \
                self.assertRaises(SystemExit) as leaving:
            cli.main(["dialog", "REQUEST"])
        dialog.assert_called_once_with(["REQUEST"])
        self.assertEqual(leaving.exception.code, 0)

    def test_a_background_run_before_pairing_stays_quiet(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(cli, "config_path", return_value=Path(tmp) / "missing.json"), \
                patch("partyline_helper.links.claim_run", return_value=True), \
                patch("partyline_helper.desktop.Desktop") as opening, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            cli.main(["run", "--log", str(Path(tmp) / "helper.log")])
        opening.assert_not_called()
        self.assertIn("Not paired yet", out.getvalue())

    def test_import_error_reports_bundled_component_when_frozen_and_extra_hint_when_unfrozen(self):
        for frozen, exc, expected, forbidden in (
            (True, ModuleNotFoundError("No module named 'win32com'", name="win32com"),
             "missing a bundled component (win32com)", "uv sync --extra helper"),
            (True, ImportError("broken"),
             "missing a bundled component.", "uv sync --extra helper"),
            (False, ModuleNotFoundError("No module named 'pystray'", name="pystray"),
             "uv sync --extra helper", "bundled component"),
        ):
            with self.subTest(frozen=frozen, name=exc.name), \
                    patch.object(sys, "frozen", frozen, create=True), \
                    patch("partyline_helper.links.dispatch", side_effect=exc), \
                    patch.object(cli, "fail") as failed, \
                    self.assertRaises(SystemExit) as leaving:
                cli.main(["install"])
            self.assertEqual(leaving.exception.code, 1)
            message = failed.call_args.args[0]
            self.assertIn(expected, message)
            self.assertNotIn(forbidden, message)

    def test_run_wires_status_and_the_tray_on_windows_only(self):
        with patch("partyline_helper.desktop.Desktop", return_value=Mock(scale=1)), \
                patch.object(cli, "load_config", return_value={}), \
                patch("partyline_helper.terminal.Terminal"), \
                patch("partyline_helper.links.claim_run", return_value=True), \
                patch("partyline_helper.client.serve", new=AsyncMock()) as serving, \
                patch("partyline_helper.tray.start_tray") as starting, \
                patch.object(cli, "tray_wanted", return_value=True):
            cli.main(["run"])
        self.assertIsInstance(serving.call_args.kwargs["status"], Status)
        starting.assert_called_once_with(serving.call_args.kwargs["status"])
        starting.return_value.stop.assert_called_once_with()


class DetachedRunUsesDialogsTests(unittest.IsolatedAsyncioTestCase):
    """Greg's Windows test: a detached run has NUL as stdin, which looks like a tty, so consent went to an
    invisible y/N prompt in the log. Background runs now always use the native dialog."""

    def terminal_dialog(self, argv, terminal=True, frozen=False):
        config = Path(self.enterContext(tempfile.TemporaryDirectory())) / "config.json"
        config.write_text("{}")
        with patch("partyline_helper.desktop.Desktop", return_value=Mock(scale=1)), \
                patch.object(cli, "load_config", return_value={}), \
                patch.object(cli, "config_path", return_value=config), \
                patch("partyline_helper.terminal.Terminal") as building, \
                patch("partyline_helper.client.serve", new=Mock()), \
                patch.object(cli.asyncio, "run", side_effect=lambda work: work.close()), \
                patch("partyline_helper.links.claim_run", return_value=True), \
                patch("partyline_helper.prompts.interactive", return_value=terminal), \
                patch.object(sys, "frozen", frozen, create=True), \
                contextlib.redirect_stdout(io.StringIO()):
            cli.main([*argv, "--no-tray"])
        return building.call_args.kwargs["dialog"]

    def test_a_detached_log_run_picks_the_dialog_even_though_stdin_looks_like_a_terminal(self):
        from partyline_helper import prompts
        self.assertIs(self.terminal_dialog(["run", "--log", "helper.log"]), prompts.confirm)

    def test_the_frozen_exe_always_picks_the_dialog(self):
        from partyline_helper import prompts
        self.assertIs(self.terminal_dialog(["run"], frozen=True), prompts.confirm)

    def test_a_run_from_a_real_terminal_keeps_the_prompt(self):
        self.assertIsNone(self.terminal_dialog(["run"]))
        from partyline_helper import prompts
        self.assertIs(self.terminal_dialog(["run"], terminal=False), prompts.confirm)

    async def test_tool_consent_in_that_mode_asks_the_dialog_and_prints_no_prompt(self):
        from partyline_helper.terminal import Terminal
        asked = []

        async def dialog(title, message, timeout, sleep):
            asked.append((title, message))
            return True
        terminal = Terminal(read_stdin=False, dialog=dialog)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertTrue(await terminal.ask("Allow tool access? [y/N] ", dialog=("Control", "Allow?")))
        self.assertEqual((asked, out.getvalue()), ([("Control", "Allow?")], ""))


if __name__ == "__main__":
    unittest.main()
