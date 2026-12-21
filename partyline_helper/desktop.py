"""Physical desktop coordinates and platform permission guards."""
import ctypes
from ctypes import wintypes
import os
import sys


def prepare():
    if sys.platform.startswith("linux") and (os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
                                              or os.environ.get("WAYLAND_DISPLAY")):
        raise RuntimeError("Wayland is not supported yet "
                           "(needs the xdg-desktop-portal ScreenCast/RemoteDesktop route)")
    if sys.platform == "win32":
        # Must precede initializing the Windows Graphics Capture backend.
        context = ctypes.windll.user32.SetProcessDpiAwarenessContext
        context.argtypes, context.restype = [ctypes.c_void_p], wintypes.BOOL
        if not context(ctypes.c_void_p(-4)):
            awareness = ctypes.windll.shcore.SetProcessDpiAwareness
            awareness.argtypes, awareness.restype = [ctypes.c_int], ctypes.c_long
            awareness(2)


class Desktop:
    def __init__(self):
        prepare()
        from pynput.mouse import Controller
        self.scale = 1.0
        self.pointer_y_offset = 0
        if sys.platform == "darwin":
            from .retina import pointer_y_offset, scale_factor
            self.scale = scale_factor()
            self.pointer_y_offset = pointer_y_offset()
        try:
            self.mouse = Controller()
        except Exception as exc:
            raise RuntimeError("Unable to initialize pointer access") from exc

    @property
    def supports_capture(self):
        return sys.platform == "win32"

    def monitors(self):
        if not self.supports_capture:
            return []
        result = []
        monitors = []
        callback = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
        callback_type = callback(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                 ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

        def collect(handle, _dc, rectangle, _data):
            rect = rectangle.contents
            monitors.append((handle, rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top))
            return 1

        displays = ctypes.windll.user32.EnumDisplayMonitors
        displays.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), callback_type, wintypes.LPARAM]
        displays.restype = wintypes.BOOL
        displays(None, None, callback_type(collect), 0)
        dpi = ctypes.windll.shcore.GetDpiForMonitor
        dpi.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.POINTER(ctypes.c_uint),
                        ctypes.POINTER(ctypes.c_uint)]
        dpi.restype = ctypes.c_long
        for index, (handle, x, y, width, height) in enumerate(monitors, 1):
            dx, dy = ctypes.c_uint(), ctypes.c_uint()
            dpi(handle, 0, ctypes.byref(dx), ctypes.byref(dy))
            result.append(dict(id=index, x=x, y=y, width=width, height=height,
                               scale=dx.value / 96 or 1.0, primary=x == 0 and y == 0))
        return result

    def pointer(self):
        x, y = self.mouse.position
        return round(x * self.scale), round((y + self.pointer_y_offset) * self.scale)

    def close(self):
        pass
