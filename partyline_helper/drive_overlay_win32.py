"""A separate mouse-transparent window owned by the HUD message thread."""
from .drive_layered import create, present, work_area
from .drive_overlay import position, render


class Overlay:
    def __init__(self, user, gdi):
        self.user, self.gdi = user, gdi
        self.hwnd = create(user, transparent=True)

    def show(self, note, scale, caption=False):
        if note is None:
            self.user.ShowWindow(self.hwnd, 0)
            return
        scale = note.scale or scale
        area = work_area(self.user, note.anchor if note.anchor and None not in note.anchor else note.origin)
        image = render(note, scale, (area.right-area.left, area.bottom-area.top))
        xy = position(area, image.size, note.anchor, scale, caption)
        present(self.user, self.gdi, self.hwnd, image, xy)
        self.user.ShowWindow(self.hwnd, 4)

    def close(self):
        self.user.DestroyWindow(self.hwnd)
