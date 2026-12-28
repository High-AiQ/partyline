"""How the persistent UIA thread waits for its next read."""
import ctypes as c
import sys
from ctypes import wintypes as w
from queue import Empty, SimpleQueue

from .drive_layered import bind

INFINITE = WAIT_FAILED = 0xFFFFFFFF
QS_ALLINPUT, MWMO_INPUTAVAILABLE, PM_REMOVE = 0x4FF, 4, 1


class MessageQueue:
    """Jobs for a thread in a COM single-threaded apartment, which must dispatch window messages while idle:
    COM delivers calls into the apartment through them."""
    def __init__(self, user=None, kernel=None):
        self.user, self.kernel = user or c.WinDLL("user32"), kernel or c.WinDLL("kernel32")
        bind(self.kernel.CreateEventW, w.HANDLE, c.c_void_p, w.BOOL, w.BOOL, w.LPCWSTR)
        bind(self.kernel.SetEvent, w.BOOL, w.HANDLE)
        bind(self.user.MsgWaitForMultipleObjectsEx, w.DWORD, w.DWORD, c.POINTER(w.HANDLE), w.DWORD, w.DWORD,
             w.DWORD)
        bind(self.user.PeekMessageW, w.BOOL, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
        bind(self.user.DispatchMessageW, c.c_ssize_t, c.POINTER(w.MSG))
        self.jobs = SimpleQueue()
        self.ready = w.HANDLE(self.kernel.CreateEventW(None, False, False, None))  # auto-reset
        if not self.ready:
            raise OSError("Could not create the UI Automation queue event")

    def put(self, job):
        self.jobs.put(job)
        self.kernel.SetEvent(self.ready)

    def get(self):
        message = w.MSG()
        while True:
            try:
                return self.jobs.get_nowait()
            except Empty:
                pass
            if self.user.MsgWaitForMultipleObjectsEx(1, c.byref(self.ready), INFINITE, QS_ALLINPUT,
                                                     MWMO_INPUTAVAILABLE) == WAIT_FAILED:
                return self.jobs.get()  # keep serving reads rather than spin or lose the thread
            # One message per pass, so a burst cannot hold up a read.
            if self.user.PeekMessageW(c.byref(message), None, 0, 0, PM_REMOVE):
                self.user.DispatchMessageW(c.byref(message))


def job_queue():
    return MessageQueue() if sys.platform == "win32" else SimpleQueue()
