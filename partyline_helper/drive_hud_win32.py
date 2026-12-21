"""Topmost, non-activating Desktop Drive windows on a single message thread."""
import ctypes as c
import threading
from ctypes import wintypes as w

from .drive_hooks import DragTracker
from .drive_hud import HEIGHT, WIDTH, Card, render
from .drive_input import EVENT_TAG
from .drive_layered import bind, configure, create, present, work_area
from .drive_overlay_win32 import Overlay

REDRAW, NOTE, AVOID = 0x8001, 0x8002, 0x8003
DRAG_MOVE, DRAG_END = 0x8004, 0x8005
REVEAL = (.18, .47, .70, .86, .96, 1.0)


def reveal(image, scale, progress):
    """Open the caption from the center without rescaling the orb or its controls."""
    if progress == 1:
        return image, 0
    inset = round((image.width-WIDTH*scale)*(1-progress)/2)
    height = image.height-round((image.height-HEIGHT*scale)*(1-progress))
    image = image.crop((inset, 0, image.width-inset, height))
    start = round(92*scale)
    alpha = image.getchannel("A")
    bottom = alpha.crop((0, start, image.width, height))
    alpha.paste(bottom.point(lambda a: a*progress), (0, start))
    image.putalpha(alpha)
    return image, inset


def clamp(area, size, left, top):
    return (max(area.left, min(left, area.right-size[0])),
            max(area.top, min(top, area.bottom-size[1])))


def placement(rect, area, points, surface):
    """Keep both ends of a drag reachable. Transparent margins never obstruct a target."""
    width, height = rect.right - rect.left, rect.bottom - rect.top

    def free(left, top):
        for x, y in points:
            dx, dy = x-left, y-top
            if 0 <= dx < width and 0 <= dy < height and surface.getpixel((dx, dy))[3]:
                return False
        return True

    if free(rect.left, rect.top):
        return None
    for x in (area.left+12, area.right-width-12):
        for y in (area.top+12, area.bottom-height-12):
            pos = clamp(area, (width, height), x, y)
            if free(*pos):
                return pos
    raise OSError("Desktop controls obstruct target")


class Window:
    hwnd = drag = note = tracker = None
    closing = False
    inset = 0
    step = len(REVEAL)-1

    def __init__(self, emit):
        self.emit = emit
        self.visible = False
        self.card = self.painted = Card()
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
            self.user.PostMessageW(self.hwnd, REDRAW, 0, 0)

    def overlay(self, note):
        self.note = note
        if self.hwnd:
            self.user.PostMessageW(self.hwnd, NOTE, 0, 0)

    def talk_at(self, x, y):
        if not self.visible or not self.painted.connected:
            return False
        point = w.POINT(x, y)
        if not self.user.ScreenToClient(self.hwnd, c.byref(point)):
            return False
        return self.painted.button((point.x+self.inset)/self.scale, point.y/self.scale) == "talk"

    def avoid(self, *points):
        if not self.visible:
            return 1
        self.targets = points
        if not self.hwnd or not self.user.SendMessageW(self.hwnd, AVOID, 0, 0):
            raise OSError("Cannot move desktop controls")

    def rect(self):
        rect = w.RECT()
        if not self.user.GetWindowRect(self.hwnd, c.byref(rect)):
            raise OSError("Desktop controls unavailable")
        return rect

    def paint(self, initial=False):
        card = self.card
        if not card.connected:
            self.visible = False
            self.user.ShowWindow(self.hwnd, 0)  # SW_HIDE
            self.user.KillTimer(self.hwnd, 1)
            self.cancel_drag()
            self.step = len(REVEAL)-1
            self.painted, self.inset, self.surface = card, 0, None
            return
        transition = bool(card.caption) != bool(self.painted.caption)
        if transition:
            if self.note and self.note.anchor is None:
                self.layer.show(self.note, self.scale, bool(card.caption))
            self.step = len(REVEAL)-1
            if card.caption and self.user.SetTimer(self.hwnd, 1, 16, None):
                self.step = 0
            else:
                self.user.KillTimer(self.hwnd, 1)
        image, inset = reveal(render(card, self.scale), self.scale, REVEAL[self.step])
        if initial or not self.visible:
            mid = (self.area.left+self.area.right)//2
            top = self.area.top + round(10*self.scale)
        else:
            rect = self.rect()
            mid, top = (rect.left+rect.right)//2, rect.top
        pos = clamp(self.area, image.size, mid-image.width//2, top)
        present(self.user, self.gdi, self.hwnd, image, pos)
        self.painted, self.inset, self.surface = card, inset, image
        if not self.visible:
            self.user.ShowWindow(self.hwnd, 8)  # SW_SHOWNA
            self.visible = True

    def move(self, x, y):
        return self.user.SetWindowPos(self.hwnd, None, x, y, 0, 0, 0x15)

    def close(self):
        self.closing = True
        if self.hwnd:
            self.user.PostMessageW(self.hwnd, 0x10, 0, 0)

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
        self.gdi = c.WinDLL("gdi32")
        configure(u, self.gdi)
        hwnd = create(u)
        overlay = None
        try:
            overlay = self.layer = Overlay(u, self.gdi)
            self.scale = max(1, u.GetDpiForWindow(hwnd)/96)
            self.area = work_area(u)
            proc = c.WINFUNCTYPE(c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)(self.dispatch)
            setter = getattr(u, "SetWindowLongPtrW", None) or u.SetWindowLongW
            bind(setter, c.c_ssize_t, w.HWND, c.c_int, c.c_void_p)
            if not setter(hwnd, -4, proc):
                raise OSError("Could not configure desktop controls")
            self.tracker = DragTracker(u, hwnd, DRAG_MOVE, DRAG_END)
            self.hwnd = hwnd
            self.paint(initial=True)
            if self.closing:
                return
            self.ready.set()
            msg = w.MSG()
            while u.GetMessageW(c.byref(msg), None, 0, 0) > 0:
                u.DispatchMessageW(c.byref(msg))
        finally:
            self.cancel_drag()
            if overlay:
                overlay.close()
            if u.IsWindow(hwnd):
                u.DestroyWindow(hwnd)

    def primary_down(self):
        # GetAsyncKeyState uses physical button codes even for a logical left click.
        key = 2 if self.user.GetSystemMetrics(23) else 1  # SM_SWAPBUTTON
        return bool(self.user.GetAsyncKeyState(key) & 0x8000)

    def cancel_drag(self):
        self.drag = None
        if self.tracker:
            self.tracker.stop()

    def drag_to(self, x, y, released):
        if not self.drag:
            return
        sx, sy, mid, top, dragging = self.drag
        dx, dy = x-sx, y-sy
        if dragging or max(abs(dx), abs(dy)) > 4*self.scale:
            self.drag = (sx, sy, mid, top, True)
            rect = self.rect()
            size = rect.right-rect.left, rect.bottom-rect.top
            self.move(*clamp(self.area, size, mid+dx-size[0]//2, top+dy))
        if released:
            self.cancel_drag()

    def mouse(self, msg, wp, lp):
        if not self.visible or self.user.GetMessageExtraInfo() == EVENT_TAG:
            return
        px, py = c.c_short(lp).value, c.c_short(lp >> 16).value
        if msg == 0x201:
            if self.drag:
                self.cancel_drag()
            x, y = (px+self.inset)/self.scale, py/self.scale
            button = self.painted.button(x, y)
            if button == "disconnect":
                self.emit({"disconnect": True})
            elif (x-self.painted.size[0]/2)**2 + (y-32)**2 <= 26**2:
                r = self.rect()
                self.drag = (r.left+px, r.top+py, (r.left+r.right)//2, r.top, button is None)
                self.tracker.start()
                # A quick release can precede installation. Leave that click to
                # WM_LBUTTONUP and never retain a global hook after the press.
                if not self.primary_down():
                    self.tracker.stop()
        elif self.drag:
            if msg == 0x200 and not wp & 1:  # No MK_LBUTTON, e.g. after losing the release
                self.cancel_drag()
            elif msg == 0x202 or not self.tracker.handle:
                r = self.rect()
                self.drag_to(r.left+px, r.top+py, msg == 0x202)

    def dispatch(self, hwnd, msg, wp, lp):
        u = self.user
        try:
            if msg == 0x113 and wp == 1:  # WM_TIMER, finite caption reveal
                self.step = min(self.step+1, len(REVEAL)-1)
                if self.step == len(REVEAL)-1:
                    u.KillTimer(hwnd, 1)
                self.paint()
                return 0
            if msg == REDRAW:
                if self.drag and not self.primary_down():
                    self.cancel_drag()
                if self.painted != self.card or self.inset:
                    self.paint()
                return 0
            if msg == NOTE:
                self.layer.show(self.note, self.scale, bool(self.painted.caption))
                return 0
            if msg == AVOID:
                if not self.visible:
                    return 1
                pos = placement(self.rect(), self.area, self.targets, self.surface)
                return int(pos is None or self.move(*pos))
            if msg == 0x2E0:  # WM_DPICHANGED
                self.scale = max(1, (wp & 65535)/96)
                self.area = work_area(u)
                self.paint(initial=True)
                self.layer.show(self.note, self.scale, bool(self.painted.caption))
                return 0
            if msg == 0x7E:  # WM_DISPLAYCHANGE invalidates the session's pixel mapping.
                self.emit({"display_changed": True})
                self.area = work_area(u)
                self.paint(initial=True)
            if msg in (0x1F, 0x215):  # WM_CANCELMODE / WM_CAPTURECHANGED
                self.cancel_drag()
            if msg in (DRAG_MOVE, DRAG_END):
                self.drag_to(c.c_int32(wp).value, c.c_int32(lp).value, msg == DRAG_END)
                return 0
            if msg in (0x200, 0x201, 0x202):
                self.mouse(msg, wp, lp)
                return 0
            if msg == 2:
                u.PostQuitMessage(0)
            return u.DefWindowProcW(hwnd, msg, wp, lp)
        except Exception:
            u.PostQuitMessage(1)
            return 0
