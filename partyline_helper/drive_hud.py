"""Desktop Drive emblem. All hit testing uses the same logical coordinates as painting."""
import os
from bisect import bisect_right
from dataclasses import dataclass
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageFont

BADGES = {
    "disconnected": ("Connect", "#94a6bc"),
    "idle": ("Ready", "#70ebc6"),
    "listening": ("Listening", "#8ecaff"),
    "speaking": ("Speaking", "#ff9fba"),
    "thinking": ("Thinking", "#bfabff"),
    "driving": ("Driving", "#ffad78"),
    "needs_input": ("Needs input", "#ffd08a"),
    "paused": ("Paused", "#ffd08a"),
}
WIDTH, HEIGHT = 148, 96
EXPANDED = 340, 124


@dataclass(frozen=True)
class Card:
    status: str = "disconnected"
    text: str = ""
    owner: str = ""
    line: str | None = None
    mic: str = ""
    hands_free: bool = True
    caption: str = ""
    messages: tuple[dict, ...] = ()
    target: dict | None = None

    @classmethod
    def from_hud(cls, message):
        caption = " ".join((message.get("caption") or "").split())
        return cls(message["status"], message.get("text", ""), message.get("owner_label", ""),
                   message.get("line_name"), caption=caption if message["status"] != "disconnected" else "",
                   messages=tuple(message.get("messages", ())), target=message.get("target"))

    @property
    def connected(self):
        return self.status != "disconnected"

    @property
    def size(self):
        return EXPANDED if self.caption else (WIDTH, HEIGHT)

    @property
    def badge(self):
        if self.mic == "Speaking" or self.mic and self.status == "idle":
            return BADGES[self.mic.lower()]
        return BADGES.get(self.status, BADGES["idle"])

    def button(self, x, y):
        x -= self.size[0] / 2
        orb = x*x + (y-32)**2 <= 26**2
        pill = max(0, abs(x)-45)**2 + (y-76)**2 <= 13**2
        if orb or pill:
            if not self.connected:
                return "connect"
            if pill and x >= 34:
                return "disconnect"
            if self.hands_free:
                return "talk"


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
        if len(rest) <= 128 and face.getlength(rest) <= width:
            yield rest
            return
        last = row == rows - 1
        lengths = range(1, min(128, len(rest))+1)
        end = bisect_right(lengths, width, key=lambda n: face.getlength(rest[:n] + ("…" if last else "")))
        if last:
            yield rest[:end].rstrip() + "…"
            return
        split = rest.rfind(" ", 0, end+1)
        end = split if split > 0 else max(end, 1)
        yield rest[:end]
        rest = rest[end:].lstrip()


@lru_cache(maxsize=24)
def emblem(accent):
    """Draw at 4x with a translucent halo, a burnished rim and split signal arcs."""
    mask = Image.new("L", (288, 256))

    def ring(radius):
        return (144-radius, 128-radius, 144+radius, 128+radius)

    ImageDraw.Draw(mask).ellipse(ring(104), 186)
    layer = Image.new("RGBA", mask.size, accent)
    layer.putalpha(mask.filter(ImageFilter.GaussianBlur(13)))
    draw = ImageDraw.Draw(layer)
    draw.ellipse(ring(104), "#0b101a", accent, 5)
    draw.ellipse(ring(96), "#1a2331", "#495366", 2)
    draw.ellipse(ring(88), "#101824")
    draw.chord(ring(87), 198, 342, "#1f2d3d")
    for radius, start, end, color in (
        (80, 143, 284, "#e39b63"), (80, 323, 464, "#4fd4bd"),
        (62, 202, 305, "#ffd59a"), (62, 22, 125, "#84f3d7"),
    ):
        draw.arc(ring(radius), start, end, color, 7)
    for i, height in enumerate((9, 23, 40, 18, 31, 14, 6)):
        x = 144 + (i-3)*17
        draw.rounded_rectangle((x-5, 128-height, x+5, 128+height), 5,
                               "#ffca89" if i < 3 else "#86f6d9")
    return layer


def render(card, scale=1.0):
    width, height = card.size
    title, accent = card.badge
    image = Image.new("RGBA", (width*4, height*4))
    mid = image.width//2
    image.alpha_composite(emblem(accent), (mid-144, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((mid-232, 252, mid+232, 356), 52, "#101825f5", "#566478ed", 4)
    dot = mid - (182 if card.connected else 131)
    if card.mic:
        draw.ellipse((dot-22, 282, dot+22, 326), outline=BADGES[card.mic.lower()][1], width=4)
    draw.ellipse((dot-13, 291, dot+13, 317), accent)
    face = font(44, True)
    if face.getlength(title) > 254:
        face = font(int(44*254/face.getlength(title)), True)
    draw.text((mid + (-18 if card.connected else 22), 302), title,
              "#f6f9ff", face, anchor="mm")
    if card.connected:
        draw.line((mid+134, 281, mid+134, 327), "#46556b", 3)
        for dy in (-12, 12):
            draw.line((mid+167, 304-dy, mid+191, 304+dy), "#d6e2f0", 6)
    if card.caption:
        face = font(52, False)
        caption = card.caption
        if face.getlength(caption[-128:]) > 1224 or len(caption) > 128:
            # Keep the newest words visible as transcription grows.
            count = bisect_right(range(1, min(len(caption), 128)+1), 1224,
                                 key=lambda n: face.getlength("…" + caption[-n:]))
            caption = "…" + caption[-count:].lstrip()
        half = round(face.getlength(caption)/2) + 48
        draw.rounded_rectangle((mid-half, 376, mid+half, 484), 54, "#11151ee8", "#526176da", 4)
        draw.text((mid, 426), caption, "#f5f8ff", face, anchor="mm")
    return image.resize(tuple(round(n*scale) for n in card.size), Image.Resampling.LANCZOS)
