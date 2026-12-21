"""Passive low-level Windows hooks. Only positions and event kinds leave this thread."""
import ctypes as c
import os
import threading
import time
from ctypes import wintypes as w

from .drive_input import EVENT_TAG, vk
from .drive_layered import bind, messages

MODIFIERS = {160: 16, 161: 16, 162: 17, 163: 17, 164: 18, 165: 18, 92: 91}
BUTTONS = {0x201: "left", 0x204: "right", 0x207: "middle", 0x20B: "extra"}


class Classifier:
    def __init__(self, geometry, hotkey="ctrl+space", double_time=.4, tolerance=(4, 4)):
        self.geometry = geometry
        self.hotkey = {vk(k.strip()) for k in hotkey.split("+")}
        if 27 in self.hotkey:
            raise ValueError("Escape is reserved for emergency stop")
        self.down = set()
        self.talking = False
        self.last_escape = self.last_click = self.press = None
        self.double_time, self.tolerance = double_time, tolerance

    def key(self, code, pressed, now, tag=0, injected=False):
        if tag == EVENT_TAG or injected:
            return
        repeat = code in self.down
        if pressed:
            self.down.add(code)
        else:
            self.down.discard(code)
        active = {MODIFIERS.get(key, key) for key in self.down}
        if self.talking and not self.hotkey <= active:
            self.talking = False
            return {"talk": False}
        if not pressed or repeat:
            return
        if self.hotkey == active:
            self.talking = True
            return {"talk": True}
        if code == 27:
            if self.last_escape is not None and now - self.last_escape <= .4:
                self.last_escape = None
                return {"kind": "escape_double"}
            self.last_escape = now
        return {"kind": "key"}

    def mouse(self, msg, x, y, now, tag=0, injected=False, hwnd=None, hud=None, talk_at=None, scale=1):
        if tag == EVENT_TAG or injected:
            return
        over = hud and hwnd == hud
        if self.press and msg in (0x200, 0x202):
            sx, sy = self.press
            if max(abs(x-sx), abs(y-sy)) > 4*scale:
                self.press = None
            elif msg == 0x202:
                self.press = None
                if over and talk_at and talk_at(x, y):
                    return {"hands_free": True}
        if msg == 0x201:
            self.press = (x, y) if over and talk_at and talk_at(x, y) else None
        if over:
            return
        if msg == 0x200:
            kind = "move"
        elif msg in BUTTONS:
            kind = "right" if msg == 0x204 else "click"
            last, self.last_click = self.last_click, None
            if msg == 0x201:
                if (last and now - last[0] <= self.double_time and abs(last[1]-x) <= self.tolerance[0]
                        and abs(last[2]-y) <= self.tolerance[1]):
                    kind = "double"
                else:
                    self.last_click = now, x, y
        else:
            return
        px, py = self.geometry.jpeg(x, y)
        return dict(kind=kind, x=px, y=py, button=BUTTONS.get(msg))


class KeyEvent(c.Structure):
    _fields_ = [("code", w.DWORD), ("scan", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", c.c_size_t)]


class MouseEvent(c.Structure):
    _fields_ = [("point", w.POINT), ("data", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", c.c_size_t)]


def hook_bindings(u):
    proc = c.WINFUNCTYPE(c.c_ssize_t, c.c_int, w.WPARAM, w.LPARAM)
    u.SetWindowsHookExW.argtypes = [c.c_int, proc, w.HMODULE, w.DWORD]
    u.SetWindowsHookExW.restype = w.HANDLE
    bind(u.UnhookWindowsHookEx, w.BOOL, w.HANDLE)
    u.CallNextHookEx.argtypes = [w.HANDLE, c.c_int, w.WPARAM, w.LPARAM]
    u.CallNextHookEx.restype = c.c_ssize_t
    return proc


class DragTracker:
    """Observe physical movement outside a non-activating window only during an emblem drag."""

    handle = None

    def __init__(self, user, hwnd, move, release):
        self.user = user
        kernel = c.WinDLL("kernel32")
        bind(kernel.GetModuleHandleW, w.HMODULE, w.LPCWSTR)
        self.module = kernel.GetModuleHandleW(None)

        @hook_bindings(user)
        def track(code, msg, ptr):
            if code >= 0 and msg in (0x200, 0x202):
                event = MouseEvent.from_address(ptr)
                if not event.flags & 1 and event.extra != EVENT_TAG:
                    target = move if msg == 0x200 else release
                    user.PostMessageW(hwnd, target, event.point.x, event.point.y)
            return user.CallNextHookEx(None, code, msg, ptr)

        self.callback = track

    def start(self):
        if not self.handle:
            self.handle = self.user.SetWindowsHookExW(14, self.callback, self.module, 0)

    def stop(self):
        if self.handle:
            self.user.UnhookWindowsHookEx(self.handle)
            self.handle = None


class Hooks:
    def __init__(self, geometry, hud, emit):
        self.geometry, self.hud, self.emit = geometry, hud, emit
        self.ready = threading.Event()
        self.closing = False
        self.installed = False
        self.thread = threading.Thread(target=self.run, name="drive-hooks", daemon=True)

    def start(self):
        self.thread.start()
        if not self.ready.wait(2) or not self.installed:
            self.stop()
            raise RuntimeError("Desktop input hooks unavailable")

    def stop(self):
        self.closing = True
        if self.installed:
            self.user.PostThreadMessageW(self.thread.native_id, 0x12, 0, 0)

    def run(self):
        try:
            self.pump()
        finally:
            self.installed = False
            self.ready.set()
            if not self.closing:
                self.emit({"kind": "escape_double"})

    def pump(self):  # pragma: no cover - Windows message pump
        u = self.user = c.WinDLL("user32")
        kernel = c.WinDLL("kernel32")
        messages(u)
        bind(kernel.GetModuleHandleW, w.HMODULE, w.LPCWSTR)
        bind(u.PostThreadMessageW, w.BOOL, w.DWORD, w.UINT, w.WPARAM, w.LPARAM)
        bind(u.GetDoubleClickTime, w.UINT)
        bind(u.GetSystemMetrics, c.c_int, c.c_int)
        bind(u.PeekMessageW, w.BOOL, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
        proc = hook_bindings(u)
        u.WindowFromPoint.argtypes = [w.POINT]
        u.WindowFromPoint.restype = w.HWND
        classifier = Classifier(self.geometry, os.getenv("PARTYLINE_DRIVE_HOTKEY", "ctrl+space"),
                                u.GetDoubleClickTime()/1000, (u.GetSystemMetrics(36)//2,
                                                              u.GetSystemMetrics(37)//2))

        def callback(keyboard):
            @proc
            def hook(code, msg, ptr):
                try:
                    if code >= 0 and not self.closing:
                        now = time.monotonic()
                        if keyboard:
                            k = KeyEvent.from_address(ptr)
                            event = classifier.key(k.code, msg in (0x100, 0x104), now, k.extra, k.flags & 16)
                            if event and event.get("kind") == "key":
                                point = w.POINT()
                                if u.GetCursorPos(c.byref(point)):
                                    event["x"], event["y"] = self.geometry.jpeg(point.x, point.y)
                        else:
                            m = MouseEvent.from_address(ptr)
                            event = classifier.mouse(msg, m.point.x, m.point.y, now, m.extra, m.flags & 1,
                                                     u.WindowFromPoint(m.point), self.hud.hwnd,
                                                     self.hud.talk_at, self.hud.scale)
                        if event:
                            self.emit(event)
                except Exception:
                    u.PostQuitMessage(1)
                return u.CallNextHookEx(None, code, msg, ptr)
            return hook

        callbacks = (callback(True), callback(False))
        handles = []
        msg = w.MSG()
        try:
            u.PeekMessageW(c.byref(msg), None, 0, 0, 0)
            for ident, fn in enumerate(callbacks, 13):  # WH_KEYBOARD_LL, WH_MOUSE_LL
                handle = u.SetWindowsHookExW(ident, fn, kernel.GetModuleHandleW(None), 0)
                if not handle:
                    raise OSError("Could not register desktop hooks")
                handles.append(handle)
            self.installed = True
            self.ready.set()
            while not self.closing and u.GetMessageW(c.byref(msg), None, 0, 0) > 0:
                u.DispatchMessageW(c.byref(msg))
        finally:
            for handle in handles:
                u.UnhookWindowsHookEx(handle)
