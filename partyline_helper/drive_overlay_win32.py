"""Capture-excluded, click-through floating desktop text overlay window (Win32)."""
import ctypes as c
import sys
import threading
from ctypes import wintypes as w

from .drive_hud import OverlayCard, render_overlay
from .drive_hud_win32 import exclude

WM_APP_SYNC = 0x8001


class _MonitorInfo(c.Structure):
    _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]


def overlay_rect(bounds: tuple[int, int, int, int], size: tuple[int, int],
                 point: tuple[int | None, int | None] | None) -> tuple[int, int]:
    """Place an overlay inside the selected monitor's work bounds, preserving single-axis coords."""
    area_left, area_top, area_right, area_bottom = bounds
    width, height = size
    px, py = point if point is not None else (None, None)
    max_left = max(area_left + 8, area_right - width - 8)
    max_top = max(area_top + 8, area_bottom - height - 8)
    if px is not None:
        left = max(area_left + 8, min(px, max_left))
    else:
        left = area_left + max(8, (area_right - area_left - width) // 2)
    if py is not None:
        top = max(area_top + 8, min(py, max_top))
    else:
        top = area_top + 24
    return left, top


def _monitor_work_area(user, bounds: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Query the Win32 work area for the selected monitor, falling back to bounds."""
    if not hasattr(user, "MonitorFromRect") or not hasattr(user, "GetMonitorInfoW"):
        return bounds
    try:
        rect = w.RECT(*bounds)
        monitor = user.MonitorFromRect(c.byref(rect), 2)
        if not monitor:
            return bounds
        info = _MonitorInfo(cbSize=c.sizeof(_MonitorInfo))
        if user.GetMonitorInfoW(monitor, c.byref(info)):
            work = info.rcWork
            if work.right > work.left and work.bottom > work.top:
                return work.left, work.top, work.right, work.bottom
    except Exception:
        pass
    return bounds


class OverlayWindow:
    hwnd = None
    closing = False

    def __init__(self):
        self.overlay: OverlayCard | None = None
        self.point: tuple[int | None, int | None] | None = None
        self.bounds: tuple[int, int, int, int] | None = None
        self.image = None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True, name="drive-overlay")

    def start(self):
        self.thread.start()
        if not self.ready.wait(3) or not self.hwnd:
            self.close()
            raise RuntimeError("Desktop overlay unavailable")

    def show(self, overlay: OverlayCard, point: tuple[int | None, int | None] | None = None,
             bounds: tuple[int, int, int, int] | None = None):
        self.overlay = overlay
        self.point = point
        self.bounds = bounds
        if self.hwnd:
            self.user.PostMessageW(w.HWND(self.hwnd), WM_APP_SYNC, 1, 0)

    def clear(self):
        self.overlay = None
        self.point = None
        self.bounds = None
        if self.hwnd:
            self.user.PostMessageW(w.HWND(self.hwnd), WM_APP_SYNC, 0, 0)

    def close(self):
        self.closing = True
        if self.hwnd:
            self.user.PostMessageW(w.HWND(self.hwnd), 0x10, 0, 0)

    def run(self):
        try:
            self.pump()
        finally:
            self.hwnd = None
            self.ready.set()

    def pump(self):  # pragma: no cover - Windows message pump
        u = self.user = c.WinDLL("user32")
        gdi = self.gdi = c.WinDLL("gdi32")
        u.CreateWindowExW.restype = w.HWND
        u.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, *([c.c_int] * 4),
                                      w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p]
        u.SetWindowDisplayAffinity.argtypes = [w.HWND, w.DWORD]
        u.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
        u.DefWindowProcW.restype = c.c_ssize_t
        u.BeginPaint.restype = w.HDC
        u.DispatchMessageW.restype = c.c_ssize_t
        gdi.CreateRoundRectRgn.restype = w.HANDLE
        self.scale = max(1, u.GetDpiForSystem() / 96)
        area = self.area = w.RECT()
        u.SystemParametersInfoW(48, 0, c.byref(area), 0)
        # WS_EX_NOACTIVATE | TOOLWINDOW | TOPMOST | TRANSPARENT (click-through)
        hwnd = u.CreateWindowExW(0x080000A8, "STATIC", "Desktop Overlay", 0x80000000,
                                 area.left + 20, area.top + 20, 160, 48,
                                 None, None, None, None)
        if not hwnd:
            raise OSError("Could not create desktop overlay")
        handle = w.HWND(hwnd)
        try:
            exclude(u, hwnd, sys.getwindowsversion().build)
            proc = c.WINFUNCTYPE(c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)(self.dispatch)
            setter = getattr(u, "SetWindowLongPtrW", None) or u.SetWindowLongW
            setter.restype = c.c_ssize_t
            if not setter(handle, -4, proc):
                raise OSError("Could not configure desktop overlay")
            self.hwnd = hwnd
            self.ready.set()
            if self.closing:
                return
            msg = w.MSG()
            while u.GetMessageW(c.byref(msg), None, 0, 0) > 0:
                u.TranslateMessage(c.byref(msg))
                u.DispatchMessageW(c.byref(msg))
        finally:
            if u.IsWindow(handle):
                u.DestroyWindow(handle)

    def _sync(self, handle, visible: bool):  # pragma: no cover - Windows UI update
        u, gdi = self.user, self.gdi
        if not visible or self.overlay is None:
            self.image = None
            u.ShowWindow(handle, 0)
            return
        self.image = render_overlay(self.overlay, self.scale)
        width, height = self.image.size
        fallback = (self.area.left, self.area.top, self.area.right, self.area.bottom)
        work = _monitor_work_area(u, self.bounds) if self.bounds is not None else fallback
        left, top = overlay_rect(work, (width, height), self.point)
        radius = round(28 * self.scale)
        region = gdi.CreateRoundRectRgn(0, 0, width + 1, height + 1, radius, radius)
        if not u.SetWindowRgn(handle, w.HANDLE(region), False):
            gdi.DeleteObject(w.HANDLE(region))
        u.SetWindowPos(handle, -1, left, top, width, height, 0x0010)
        u.ShowWindow(handle, 4)
        u.InvalidateRect(handle, None, False)

    def dispatch(self, hwnd, msg, wp, lp):  # pragma: no cover - Windows message pump
        u, handle = self.user, w.HWND(hwnd)
        try:
            if msg == WM_APP_SYNC:
                self._sync(handle, bool(wp))
                return 0
            if msg == 0xF and self.image is not None:  # WM_PAINT
                from PIL import ImageWin

                paint = c.create_string_buffer(128)
                dc = u.BeginPaint(handle, c.byref(paint))
                try:
                    ImageWin.Dib(self.image).draw(dc, (0, 0, *self.image.size))
                finally:
                    u.EndPaint(handle, c.byref(paint))
                return 0
            if msg == 0x14:  # WM_ERASEBKGND
                return 1
            if msg == 2:
                u.PostQuitMessage(0)
            return u.DefWindowProcW(hwnd, msg, wp, lp)
        except Exception:
            u.PostQuitMessage(1)
            return 0


class OverlayController:
    """Optional lifecycle wrapper around OverlayWindow for Drive sessions."""

    def __init__(self, window_cls=OverlayWindow):
        self.window_cls = window_cls
        self.window = None
        self.current: OverlayCard | None = None

    def open(self):
        if self.window_cls is None or (sys.platform != "win32" and self.window_cls is OverlayWindow):
            return
        try:
            self.window = self.window_cls()
            self.window.start()
        except Exception:
            self.window = None

    def apply(self, message, geometry):
        if message.get("action") == "clear":
            self.clear()
            return
        card = OverlayCard.from_message(message)
        self.current = card
        if self.window:
            px = geometry.physical(card.x, 0)[0] if card.x is not None else None
            py = geometry.physical(0, card.y)[1] if card.y is not None else None
            bounds = (
                geometry.monitor_left,
                geometry.monitor_top,
                geometry.monitor_left + geometry.monitor_width,
                geometry.monitor_top + geometry.monitor_height,
            )
            self.window.show(card, (px, py), bounds)

    def clear(self):
        self.current = None
        if self.window:
            try:
                self.window.clear()
            except Exception:
                pass

    def close(self):
        self.current = None
        window, self.window = self.window, None
        if window:
            try:
                window.close()
            except Exception:
                pass
