"""Topmost, non-activating tool window. Exclude before showing even the first pixel."""
import ctypes as c
import sys
import threading
from ctypes import wintypes as w

from .drive_hud import HEIGHT, WIDTH, Card, render
from .drive_input import EVENT_TAG

WINDOWS_CAPTURE_BUILD = 19041  # Windows 10 2004
WDA_EXCLUDEFROMCAPTURE = 0x11


def exclude(user, hwnd, build):
    if build < WINDOWS_CAPTURE_BUILD or not user.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
        raise OSError("Cannot exclude desktop controls from capture")


def placement(rect, area, points):
    """Keep both ends of a drag reachable, including targets under this excluded window."""
    width, height = rect.right - rect.left, rect.bottom - rect.top

    def free(left, top):
        return all(not (left <= x < left+width and top <= y < top+height) for x, y in points)

    if free(rect.left, rect.top):
        return None
    for x in (area.left+12, area.right-width-12):
        for y in (area.top+12, area.bottom-height-12):
            if free(x, y):
                return x, y
    raise OSError("Desktop controls obstruct target")


class Window:
    hwnd = None
    closing = False

    def __init__(self, emit):
        self.emit = emit
        self.card = Card()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True, name="drive-hud")

    def start(self):
        self.thread.start()
        if not self.ready.wait(3) or not self.hwnd:
            self.close()
            raise RuntimeError("Desktop controls unavailable")

    def update(self, card):
        self.card = card
        if self.hwnd:
            self.user.InvalidateRect(w.HWND(self.hwnd), None, False)

    def talk_at(self, x, y):
        point = w.POINT(x, y)
        if not self.user.ScreenToClient(w.HWND(self.hwnd), c.byref(point)):
            return False
        return self.card.button(point.x/self.scale, point.y/self.scale) == "talk"

    def avoid(self, *points):
        hwnd = w.HWND(self.hwnd)
        rect = w.RECT()
        if not hwnd or not self.user.GetWindowRect(hwnd, c.byref(rect)):
            raise OSError("Desktop controls unavailable")
        position = placement(rect, self.area, points)
        if position and not self.user.SetWindowPos(hwnd, None, *position, 0, 0, 0x15):
            raise OSError("Cannot move desktop controls")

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
            if not self.closing:
                self.emit({"failed": True})

    def pump(self):  # pragma: no cover - Windows message pump
        u = self.user = c.WinDLL("user32")
        gdi = c.WinDLL("gdi32")
        u.CreateWindowExW.restype = w.HWND
        u.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, *([c.c_int]*4),
                                      w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p]
        u.SetWindowDisplayAffinity.argtypes = [w.HWND, w.DWORD]
        u.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
        u.DefWindowProcW.restype = c.c_ssize_t
        u.GetMessageExtraInfo.restype = c.c_ssize_t
        u.BeginPaint.restype = w.HDC
        u.DispatchMessageW.restype = c.c_ssize_t
        gdi.CreateRoundRectRgn.restype = w.HANDLE
        scale = self.scale = max(1, u.GetDpiForSystem()/96)
        width, height = round(WIDTH*scale), round(HEIGHT*scale)
        area = self.area = w.RECT()
        u.SystemParametersInfoW(48, 0, c.byref(area), 0)
        # WS_EX_NOACTIVATE | TOOLWINDOW | TOPMOST, WS_POPUP
        hwnd = u.CreateWindowExW(0x08000088, "STATIC", "Desktop Drive", 0x80000000,
                                 area.right-width-20, area.bottom-height-20, width, height,
                                 None, None, None, None)
        if not hwnd:
            raise OSError("Could not create desktop controls")
        handle = w.HWND(hwnd)
        try:
            exclude(u, hwnd, sys.getwindowsversion().build)
            radius = round(38*scale)
            region = gdi.CreateRoundRectRgn(0, 0, width+1, height+1, radius, radius)
            if not u.SetWindowRgn(handle, w.HANDLE(region), False):
                gdi.DeleteObject(w.HANDLE(region))
            proc = c.WINFUNCTYPE(c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)(self.dispatch)
            setter = getattr(u, "SetWindowLongPtrW", None) or u.SetWindowLongW
            setter.restype = c.c_ssize_t
            if not setter(handle, -4, proc):
                raise OSError("Could not configure desktop controls")
            self.hwnd = hwnd
            self.ready.set()
            if self.closing:
                return
            u.ShowWindow(handle, 4)
            msg = w.MSG()
            while u.GetMessageW(c.byref(msg), None, 0, 0) > 0:
                u.TranslateMessage(c.byref(msg))
                u.DispatchMessageW(c.byref(msg))
        finally:
            if u.IsWindow(handle):
                u.DestroyWindow(handle)

    def dispatch(self, hwnd, msg, wp, lp):
        u, handle = self.user, w.HWND(hwnd)
        try:
            if msg == 0xF:  # WM_PAINT
                from PIL import ImageWin

                paint = c.create_string_buffer(128)
                dc = u.BeginPaint(handle, c.byref(paint))
                try:
                    image = render(self.card, self.scale)
                    ImageWin.Dib(image).draw(dc, (0, 0, *image.size))
                finally:
                    u.EndPaint(handle, c.byref(paint))
                return 0
            if msg == 0x14:  # WM_ERASEBKGND
                return 1
            if msg == 0x7E:  # WM_DISPLAYCHANGE invalidates the session's pixel mapping.
                self.emit({"display_changed": True})
            if msg == 0x201:
                if u.GetMessageExtraInfo() == EVENT_TAG:
                    return 0
                button = self.card.button((lp & 65535)/self.scale, (lp >> 16)/self.scale)
                if button == "connect":
                    self.emit({"toggle": True})
                elif button != "talk":
                    # Only the global hook owns Talk. Window messages can lag behind the next press.
                    u.DefWindowProcW(hwnd, 0xA1, 2, u.GetMessagePos())  # drag by caption
                return 0
            if msg == 2:
                u.PostQuitMessage(0)
            return u.DefWindowProcW(hwnd, msg, wp, lp)
        except Exception:
            u.PostQuitMessage(1)
            return 0
