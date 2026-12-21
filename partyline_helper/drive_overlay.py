"""Click-through text notes. Anchors are in physical desktop pixels."""
import math
import re
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFilter

from .drive_hud import font, wrap

COLORS = {"white": "#f5f8ff", "red": "#ff5c6c", "amber": "#ffd08a", "green": "#70ebc6",
          "blue": "#8ecaff", "dark": "#1b2230", "black": "#0f172a", "orange": "#fb923c",
          "yellow": "#facc15", "gold": "#fbbf24", "cyan": "#22d3ee", "purple": "#c084fc",
          "pink": "#f472b6", "gray": "#94a3b8", "grey": "#94a3b8", "cream": "#f1f5f9"}
LIGHT_COLORS = {"red": "#ad233d", "amber": "#885000", "green": "#00664d", "blue": "#1958a0",
                "black": "#0f172a", "orange": "#9a3412", "yellow": "#795900", "gold": "#854d0e",
                "cyan": "#155e75", "purple": "#6b21a8", "pink": "#9d174d", "gray": "#475569",
                "grey": "#475569", "cream": "#674b38"}
SIZES = {"sm": 15, "md": 20, "lg": 30, "xl": 46}


@dataclass(frozen=True)
class Note:
    text: str
    anchor: tuple[int | None, int | None] | None = None
    color: str = "white"
    size: str = "md"
    theme: str = "dark"
    scale: float | None = None
    origin: tuple[int, int] = (0, 0)

    @classmethod
    def from_message(cls, message, encoder):
        text = (message.get("text") or "").strip()
        if message["action"] != "set" or not text:
            return None
        x, y = message.get("x"), message.get("y")
        geo = encoder.geometry
        px, py = geo.physical(x or 0, y or 0)
        anchor = None if x is None and y is None else (px if x is not None else None,
                                                        py if y is not None else None)
        return cls(text[:4096], anchor, message.get("color", "white"),
                   message.get("size", "md"), message.get("theme", "dark"),
                   encoder.monitor.get("scale"), (geo.monitor_left, geo.monitor_top))

    @property
    def ink(self):
        if re.fullmatch("#[0-9a-fA-F]{6}", self.color):
            return self.color
        if self.theme == "light":
            return LIGHT_COLORS.get(self.color, COLORS["dark"])
        return COLORS.get(self.color, COLORS["white"])


def position(area, size, anchor, scale, caption=False):
    width, height = size
    x, y = anchor or (None, None)
    left = (area.left+area.right-width)//2
    top = area.top+round((142 if caption else 114)*scale)
    if x is not None and y is not None:
        gap = round(12*scale)
        left = x+gap if x+gap+width <= area.right else x-width-gap
        top = y-height//2
    elif x is not None:
        left = x
    elif y is not None:
        top = y
    return (max(area.left, min(left, area.right-width)), max(area.top, min(top, area.bottom-height)))


def lines_for(text, face, width, limit):
    lines = []
    for paragraph in text.splitlines():
        lines.extend(wrap(paragraph, face, width, limit+1-len(lines)))
        if len(lines) > limit:
            last = lines[limit-1]
            while last and face.getlength(last+"…") > width:
                last = last[:-1]
            return lines[:limit-1] + [last+"…"]
    return lines or [""]


def render(note, scale, bounds):
    """Supersample the rounded border and shadow, keeping the bitmap work-area bounded."""
    unit = 2*scale
    size = SIZES.get(note.size, 20)
    face = font(round(unit*size), note.size == "xl")
    shadow = round(8*unit)
    pad = round(unit*(10+size*.34))
    inset = pad+shadow
    step = round(size*1.32*unit)
    width = max(1, min(round(600*unit), bounds[0]*2-2*inset))
    rows = max(1, min(12, (bounds[1]*2-2*shadow-pad)//step))
    lines = lines_for(note.text, face, width, rows)
    w = math.ceil(max(map(face.getlength, lines))) + 2*inset
    h = step*len(lines) + 2*shadow + pad
    rect = (shadow, shadow, w-shadow, h-shadow)
    radius = (h-2*shadow)//2 if len(lines) == 1 else pad
    image = Image.new("RGBA", (w, h))
    ImageDraw.Draw(image).rounded_rectangle(rect, radius, "#03091880")
    image = image.filter(ImageFilter.GaussianBlur(shadow*.44))
    draw = ImageDraw.Draw(image)
    fill, stroke = ("#fffffff0", "#d7deea") if note.theme == "light" else ("#11151ecc", "#495970aa")
    draw.rounded_rectangle(rect, radius, fill, stroke, round(unit))
    outline = round(unit) if note.color == "black" and note.theme == "dark" else 0
    for i, line in enumerate(lines):
        draw.text((inset, shadow+pad//2+step*(i+.46)), line, note.ink, face, anchor="lm",
                  stroke_width=outline, stroke_fill=COLORS["white"])
    return image.resize((min(bounds[0], w//2), min(bounds[1], h//2)), Image.Resampling.LANCZOS)
