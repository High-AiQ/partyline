"""System-tray icon: status colour, tooltip, the Stop items and Quit (pystray; Windows by default).

The icon and its menu live on pystray's own thread; every action goes through the `Status` callbacks,
which hand off to the helper's event loop thread-safely. `icon_type` is injectable so tests need no desktop.
"""
from functools import lru_cache
import platform
import threading
import webbrowser

from PIL import Image, ImageDraw

COLORS = {"offline": (128, 128, 128), "paired": (46, 160, 67),
          "tools": (130, 80, 220)}
STYLES = {
    "offline": {
        "rim": "#94a6bc", "bezel_fill": "#1c232d", "bezel_rim": "#546172",
        "disc": "#141922", "sheen": "#222936",
        "arcs": (("#807e7c", "#63778a"), ("#9aa3ae", "#7c8fa3")),
        "bars": ("#949ca8", "#7b8b9e", "#8293a6"),
    },
    "paired": {
        "rim": "#70ebc6", "bezel_fill": "#152530", "bezel_rim": "#349e84",
        "disc": "#0e1724", "sheen": "#1f2e40",
        "arcs": (("#e89c5e", "#4fd4bd"), ("#ffd59a", "#84f3d7")),
        "bars": ("#ffca89", "#70ebc6", "#86f6d9"),
    },
    "tools": {
        "rim": "#a88bff", "bezel_fill": "#1f1836", "bezel_rim": "#8250dc",
        "disc": "#151128", "sheen": "#282046",
        "arcs": (("#e89c5e", "#4fd4bd"), ("#ffd59a", "#84f3d7")),
        "bars": ("#ffca89", "#c2a8ff", "#86f6d9"),
    },
}
TITLE = "Partyline Helper"
TIP_LIMIT = 127  # szTip holds 127 UTF-16 units and a terminator; pystray raises on more


@lru_cache(maxsize=24)
def _render_icon(state, size):
    """Draw the circular Partyline emblem at >=4x supersampling, then downsample cleanly."""
    style = STYLES[state]
    canvas = max(size * 4, 256)
    scale = canvas / 256
    mid = canvas / 2

    def px(value):
        return max(1, round(value * scale))

    def ring(radius):
        delta = radius * scale
        return (mid - delta, mid - delta, mid + delta, mid + delta)

    image = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse(ring(120), fill="#0b101a", outline=style["rim"], width=px(14))
    draw.ellipse(ring(106), fill=style["bezel_fill"], outline=style["bezel_rim"], width=px(5))
    draw.ellipse(ring(98), fill=style["disc"])
    draw.chord(ring(97), 198, 342, fill=style["sheen"])

    (outer_warm, outer_cool), (inner_warm, inner_cool) = style["arcs"]
    for radius, start, end, color, width in (
        (86, 143, 284, outer_warm, 10), (86, 323, 464, outer_cool, 10),
        (66, 202, 305, inner_warm, 9), (66, 22, 125, inner_cool, 9),
    ):
        draw.arc(ring(radius), start, end, fill=color, width=px(width))

    left_bar, mid_bar, right_bar = style["bars"]
    bar_half = 6 * scale
    bar_radius = max(1, round(bar_half))
    for i, height in enumerate((11, 27, 47, 22, 36, 17, 8)):
        x = mid + (i - 3) * 19 * scale
        dy = height * scale
        color = left_bar if i < 3 else (mid_bar if i == 3 else right_bar)
        draw.rounded_rectangle((x - bar_half, mid - dy, x + bar_half, mid + dy), bar_radius, fill=color)

    return image.resize((size, size), Image.Resampling.LANCZOS)


def draw_icon(state, size=64):
    """Circular Partyline emblem tinted for the tray state (offline, paired, or local tools)."""
    return _render_icon(state, size).copy()


def units(text):
    """Length in UTF-16 code units, which is what Windows' WCHAR arrays count (an emoji is two)."""
    return len(text.encode("utf-16-le")) // 2


def tooltip(text):
    """The tooltip text, cut to what the Windows tray accepts (a longer one raises inside pystray)."""
    if units(text) <= TIP_LIMIT:
        return text
    kept, used = [], 1  # one unit for the ellipsis
    for char in text:
        used += units(char)
        if used > TIP_LIMIT:
            break
        kept.append(char)
    return "".join(kept) + "…"


def default_icon_type():  # pragma: no cover - needs a desktop
    import pystray
    return pystray


class Tray:
    def __init__(self, status, backend=None):
        self.status = status
        self.backend = backend or default_icon_type()
        self.icon = None
        self.drawing = threading.Lock()
        self.reported = set()

    def tools(self, item=None):
        return self.status.tools_active

    def open_update(self, *_):
        update = self.status.update
        if not update:
            return
        if platform.system() == "Windows":
            webbrowser.open(update[1])
        else:
            self.notify("Run the helper install command again to update.")
            print("Run the helper install command again to update.", flush=True)

    def menu(self):
        item = self.backend.MenuItem
        return self.backend.Menu(
            item(lambda _: self.status.label, None, enabled=False),
            *([item(f"Update available ({self.status.update[0]})", self.open_update)]
              if self.status.update else []),
            item("End agent session", lambda *_: self.status.request_stop_tools(),
                 enabled=lambda _: self.tools()),
            item("Stop render checks", lambda *_: self.status.request_stop_checks(),
                 enabled=lambda _: self.status.checks_active),
            *([item("Disconnect Desktop Drive" if self.status.drive_active else "Connect Desktop Drive",
                    lambda *_: self.status.drive_toggle and self.status.drive_toggle())]
              if self.status.drive_toggle else []),
            item("Install updates automatically",
                 lambda *_: self.status.request_auto_update(not self.status.auto_update),
                 checked=lambda _: self.status.auto_update),
            item("Quit Partyline Helper", lambda *_: self.status.request_quit()),
        )

    def start(self):
        # Listen first: the session may pair in the middle of building the icon.
        self.status.listeners.append(self.refresh)
        self.status.attention_listeners.append(self.notify)
        self.icon = self.backend.Icon("partyline-helper", draw_icon(self.status.state), TITLE, self.menu())
        self.icon.run_detached(setup=self.show)

    def show(self, icon):
        """pystray's setup hook: show the icon, then draw. A draw before it is visible can be lost,
        because showing it adds the icon handle built from the image it had before that draw."""
        self.apply("show", lambda: setattr(icon, "visible", True))
        self.refresh()

    def refresh(self, state=None):
        """Draw the current state; serialised, and read inside the lock so no older state lands on top.

        The menu goes first and each step stands alone: a step pystray rejects (an over-long tooltip
        raised for a shared window's title, which left the menu without its Stop item) must not skip the
        rest, and is logged once so a broken tray can be diagnosed.
        """
        with self.drawing:
            icon = self.icon
            if icon:
                self.apply("menu", lambda: self.set_menu(icon))
                self.apply("icon", lambda: setattr(icon, "icon", draw_icon(self.status.state)))
                self.apply("title", lambda: setattr(icon, "title", tooltip(f"{TITLE}: {self.status.label}")))

    def set_menu(self, icon):
        icon.menu = self.menu()
        icon.update_menu()

    def apply(self, step, action):
        try:
            action()
        except Exception as exc:  # noqa: BLE001 - a broken tray must never break the helper
            if step not in self.reported:
                self.reported.add(step)
                print(f"Tray {step} update failed: {exc!r}", flush=True)

    def notify(self, text):
        """A balloon in case the dialog is still hidden; best effort."""
        if self.icon:
            self.apply("notify", lambda: self.icon.notify(text, TITLE))

    def stop(self):
        icon, self.icon = self.icon, None
        if icon:
            self.apply("stop", icon.stop)


def start_tray(status, backend=None):
    """A running tray, or None when there is no desktop tray here (headless, missing pystray)."""
    try:
        tray = Tray(status, backend)
        tray.start()
    except Exception as exc:  # noqa: BLE001 - the helper works without a tray icon
        print(f"Tray start failed, running without a tray icon: {exc!r}", flush=True)
        return None
    return tray
