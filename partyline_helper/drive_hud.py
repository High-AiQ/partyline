"""Drive card state, layout and rendering shared by the native HUD and visual tests."""
import os
from bisect import bisect_right
from dataclasses import dataclass
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

BADGES = {
    "disconnected": ("Disconnected", "#c3cde2"),
    "idle": ("Ready", "#70ebc6"),
    "listening": ("Listening", "#ff9fba"),
    "thinking": ("Thinking", "#c4b4ff"),
    "driving": ("Driving", "#8ecaff"),
    "paused": ("Paused — Your Turn", "#ffd08a"),
    "needs_input": ("Needs input", "#ffd08a"),
}
OVERLAY_COLORS = {
    "white": "#f8fafc", "black": "#0f172a", "red": "#f87171", "orange": "#fb923c",
    "yellow": "#facc15", "gold": "#fbbf24", "green": "#4ade80", "cyan": "#22d3ee",
    "blue": "#60a5fa", "purple": "#c084fc", "pink": "#f472b6", "gray": "#94a3b8",
    "grey": "#94a3b8", "cream": "#f1f5f9",
}
OVERLAY_SIZES = {"sm": 15, "md": 20, "lg": 28, "xl": 38}
WIDTH, HEIGHT = 386, 218
CONNECT = (18, 157, 172, 199)
TALK = (183, 157, 367, 199)


@dataclass(frozen=True)
class Card:
    status: str = "disconnected"
    text: str = "Connect to share this screen and give a voice instruction."
    owner: str = ""
    line: str | None = None
    mic: str = ""
    hands_free: bool = True
    caption: str = ""

    @classmethod
    def from_hud(cls, message):
        return cls(
            message["status"],
            message["text"],
            message["owner_label"],
            message["line_name"],
            caption=message.get("caption") or "",
        )

    @property
    def connected(self):
        return self.status != "disconnected"

    @property
    def label(self):
        return "  /  ".join(filter(None, (self.owner, self.line))) or "Desktop Drive"

    def button(self, x, y):
        for name, (left, top, right, bottom) in (("connect", CONNECT), ("talk", TALK)):
            if left <= x <= right and top <= y <= bottom and (
                    name == "connect" or self.connected and self.hands_free):
                return name


@dataclass(frozen=True)
class OverlayCard:
    text: str
    x: int | None = None
    y: int | None = None
    color: str = "white"
    size: str = "md"
    theme: str = "dark"

    @classmethod
    def from_message(cls, message):
        return cls(
            text=str(message.get("text") or ""),
            x=message.get("x"),
            y=message.get("y"),
            color=str(message.get("color") or "white"),
            size=str(message.get("size") or "md"),
            theme=str(message.get("theme") or "dark"),
        )


@lru_cache(maxsize=32)
def font(size, bold):
    face = ("seguisb.ttf" if bold else "segoeui.ttf") if os.name == "nt" else (
        "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")
    try:
        return ImageFont.truetype(face, size)
    except OSError:
        return ImageFont.load_default(size)


def wrap(text, face, width, rows):
    rest = " ".join(text.split())
    for row in range(rows):
        if not rest:
            return
        if face.getlength(rest[:128]) <= width and len(rest) <= 128:
            yield rest
            return
        last = row == rows - 1
        lengths = range(1, min(128, len(rest))+1)
        end = bisect_right(lengths, width, key=lambda n: face.getlength(rest[:n] + ("…" if last else "")))
        if last:
            yield rest[:end].rstrip() + "…"
            return
        split = rest.rfind(" ", 0, end+1)
        end = split if split > 0 else end
        yield rest[:end]
        rest = rest[end:].lstrip()


def render(card, scale=1.0):
    def px(n):
        return round(n * scale)

    def box(*coords):
        return tuple(map(px, coords))

    image = Image.new("RGB", box(WIDTH, HEIGHT), "#111827")
    draw = ImageDraw.Draw(image)
    for y in range(image.height):
        t = y / image.height
        color = tuple(round(a*(1-t)+b*t) for a, b in zip((34, 45, 67), (15, 21, 34), strict=True))
        draw.line((0, y, image.width, y), fill=color)
    draw.rounded_rectangle((0, 0, image.width-1, image.height-1), px(19), outline="#495970", width=px(1))

    def label(x, y, text, size=14, bold=False, color="#f1f6ff", anchor="lm"):
        draw.text(box(x, y), text, font=font(px(size), bold), fill=color, anchor=anchor)

    title, accent = BADGES.get(card.status, BADGES["idle"])
    end = 56 + font(px(13), True).getlength(title)/scale
    draw.rounded_rectangle(box(18, 16, end, 44), px(14), "#121a2b")
    draw.ellipse(box(29, 26, 37, 34), accent)
    label(44, 29, title, 13, True, accent)
    label(366, 29, "Esc×2 to stop", 13, color="#c1cde1", anchor="rm")
    label(20, 65, next(wrap(card.label, font(px(14), True), px(346), 1), ""), 14, True, "#b8c9e4")
    message = card.caption.strip() if card.caption.strip() else card.text
    if not card.caption.strip() and card.status == "listening" and message == "Listening":
        message = "Pause to send automatically." if card.mic else "Release to send your voice instruction."
    elif not card.caption.strip() and card.status == "thinking" and message == "Thinking":
        message = "Reviewing the screen and your instruction."
    body_color = "#8ecaff" if card.caption.strip() else "#f1f6ff"
    for row, line in enumerate(wrap(message, font(px(17), False), px(346), 3)):
        label(20, 91+row*22, line, 17, color=body_color)

    draw.rounded_rectangle(box(*CONNECT), px(11), "#36445e" if card.connected else "#70ebc6")
    label(95, 177, "Disconnect" if card.connected else "Connect", 15, True,
          "#f4f7ff" if card.connected else "#122832", "mm")
    fill = {"Speaking": "#ff9fba", "Listening": "#8ecaff"}.get(card.mic, "#70ebc6")
    enabled = card.connected and card.hands_free
    ink = "#152333" if enabled else "#a1afc6"
    draw.rounded_rectangle(box(*TALK), px(11), fill if enabled else "#25334b")
    for i, h in enumerate((3, 7, 10, 6, 3)):
        draw.line(box(207+i*4, 178-h, 207+i*4, 178+h), fill=ink, width=px(2))
    if card.mic:
        label(289, 169, card.mic, 14, True, ink, "mm")
        label(289, 186, "Click to stop", 12, False, ink, "mm")
    else:
        label(289, 177, "Hands-free" if card.hands_free else "Hotkey only", 15, True, ink, "mm")
    return image


def render_overlay(overlay: OverlayCard, scale=1.0):
    def px(n):
        return max(1, round(n * scale))

    font_size = OVERLAY_SIZES.get(overlay.size, OVERLAY_SIZES["md"])
    face = font(px(font_size), True)
    pad_x, pad_y = px(18), px(12)
    max_text_w = px(560)
    lines = list(wrap(overlay.text, face, max_text_w, 8)) or [overlay.text[:80]]
    line_h = px(round(font_size * 1.32))
    content_w = max((round(face.getlength(line)) for line in lines), default=px(80))
    width = max(px(140), min(max_text_w + pad_x * 2, content_w + pad_x * 2))
    height = max(px(44), len(lines) * line_h + pad_y * 2)
    light = overlay.theme == "light"
    bg = "#f8fafc" if light else "#0f172a"
    border = "#94a3b8" if light else "#475569"
    raw_color = overlay.color.strip().lower()
    if raw_color.startswith("#") and len(raw_color) == 7:
        fg = raw_color
    else:
        fg = OVERLAY_COLORS.get(raw_color, "#0f172a" if light else "#f8fafc")
        if light and raw_color == "white":
            fg = "#0f172a"
    image = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, width - 1, height - 1), px(14), fill=bg, outline=border, width=px(2))
    for idx, line in enumerate(lines):
        draw.text((pad_x, pad_y + idx * line_h), line, font=face, fill=fg, anchor="lt")
    return image
