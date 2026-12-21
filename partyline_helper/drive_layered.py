"""Shared Win32 bindings and capture-excluded, per-pixel alpha surfaces."""
import ctypes as c
import sys
from ctypes import wintypes as w

WINDOWS_CAPTURE_BUILD = 19041
WDA_EXCLUDEFROMCAPTURE = 0x11
STYLE = 0x08080088  # NOACTIVATE | LAYERED | TOOLWINDOW | TOPMOST
TRANSPARENT = 0x20
PTR = c.c_void_p


class BitmapInfo(c.Structure):
    _fields_ = [("size", c.c_uint32), ("width", c.c_int32), ("height", c.c_int32),
                ("planes", c.c_uint16), ("bits", c.c_uint16), ("compression", c.c_uint32),
                ("bytes", c.c_uint32), ("xppm", c.c_int32), ("yppm", c.c_int32),
                ("used", c.c_uint32), ("important", c.c_uint32)]


class Blend(c.Structure):
    _fields_ = [(name, c.c_ubyte) for name in ("op", "flags", "alpha", "format")]


class MonitorInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("monitor", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]


def bind(fn, result, *args):
    fn.argtypes, fn.restype = list(args), result
    return fn


def messages(u):
    bind(u.GetMessageW, w.BOOL, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
    bind(u.DispatchMessageW, c.c_ssize_t, c.POINTER(w.MSG))
    bind(u.PostQuitMessage, None, c.c_int)
    bind(u.GetCursorPos, w.BOOL, c.POINTER(w.POINT))


def configure(u, g):
    messages(u)
    bind(u.CreateWindowExW, w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, *([c.c_int]*4),
         w.HWND, w.HMENU, w.HINSTANCE, PTR)
    bind(u.SetWindowDisplayAffinity, w.BOOL, w.HWND, w.DWORD)
    bind(u.DefWindowProcW, c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    bind(u.PostMessageW, w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    bind(u.SendMessageW, c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    bind(u.GetMessageExtraInfo, w.LPARAM)
    bind(u.SetTimer, c.c_size_t, w.HWND, c.c_size_t, w.UINT, PTR)
    bind(u.KillTimer, w.BOOL, w.HWND, c.c_size_t)
    bind(u.GetDpiForWindow, w.UINT, w.HWND)
    bind(u.MonitorFromPoint, w.HANDLE, w.POINT, w.DWORD)
    bind(u.GetMonitorInfoW, w.BOOL, w.HANDLE, c.POINTER(MonitorInfo))
    bind(u.ScreenToClient, w.BOOL, w.HWND, c.POINTER(w.POINT))
    bind(u.GetWindowRect, w.BOOL, w.HWND, c.POINTER(w.RECT))
    bind(u.SetWindowPos, w.BOOL, w.HWND, w.HWND, *([c.c_int]*4), w.UINT)
    bind(u.GetSystemMetrics, c.c_int, c.c_int)
    bind(u.GetAsyncKeyState, c.c_short, c.c_int)
    bind(u.ShowWindow, w.BOOL, w.HWND, c.c_int)
    bind(u.DestroyWindow, w.BOOL, w.HWND)
    bind(u.IsWindow, w.BOOL, w.HWND)
    bind(u.UpdateLayeredWindow, w.BOOL, w.HWND, w.HDC, c.POINTER(w.POINT), c.POINTER(w.SIZE),
         w.HDC, c.POINTER(w.POINT), w.DWORD, c.POINTER(Blend), w.DWORD)
    bind(g.CreateCompatibleDC, w.HDC, w.HDC)
    bind(g.CreateDIBSection, w.HBITMAP, w.HDC, c.POINTER(BitmapInfo), w.UINT, c.POINTER(PTR),
         w.HANDLE, w.DWORD)
    bind(g.SelectObject, w.HANDLE, w.HDC, w.HANDLE)
    bind(g.DeleteObject, w.BOOL, w.HANDLE)
    bind(g.DeleteDC, w.BOOL, w.HDC)


def exclude(user, hwnd, build):
    if build < WINDOWS_CAPTURE_BUILD or not user.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
        raise OSError("Cannot exclude desktop controls from capture")


def create(u, transparent=False):
    hwnd = u.CreateWindowExW(STYLE | (TRANSPARENT if transparent else 0), "STATIC", "Desktop Drive",
                             0x80000000, 0, 0, 1, 1, None, None, None, None)
    if not hwnd:
        raise OSError("Could not create desktop controls")
    try:
        exclude(u, hwnd, sys.getwindowsversion().build)
    except Exception:
        u.DestroyWindow(hwnd)
        raise
    return hwnd


def work_area(u, point=(0, 0)):
    info = MonitorInfo(c.sizeof(MonitorInfo))
    monitor = u.MonitorFromPoint(w.POINT(*point), 2)
    if not monitor or not u.GetMonitorInfoW(monitor, c.byref(info)):
        raise OSError("Cannot locate monitor work area")
    return info.work


def present(u, g, hwnd, image, xy):
    """Copy top-down premultiplied BGRA into a DIB, then atomically move, resize and paint."""
    dc = g.CreateCompatibleDC(None)
    if not dc:
        raise OSError("Cannot create memory DC")
    bitmap = old = None
    try:
        info = BitmapInfo(c.sizeof(BitmapInfo), image.width, -image.height, 1, 32)
        pixels = PTR()
        bitmap = g.CreateDIBSection(dc, c.byref(info), 0, c.byref(pixels), None, 0)
        if not bitmap or not pixels:
            raise OSError("Cannot allocate desktop surface")
        raw = image.convert("RGBa").tobytes("raw", "BGRa")
        c.memmove(pixels, raw, len(raw))
        old = g.SelectObject(dc, bitmap)
        if not old or not u.UpdateLayeredWindow(
                hwnd, None, c.byref(w.POINT(*xy)), c.byref(w.SIZE(*image.size)), dc,
                c.byref(w.POINT()), 0, c.byref(Blend(0, 0, 255, 1)), 2):
            raise OSError("Cannot present desktop surface")
    finally:
        if old:
            g.SelectObject(dc, old)
        if bitmap:
            g.DeleteObject(bitmap)
        g.DeleteDC(dc)
