"""Tagged SendInput records and interruptible, single-loop desktop actions."""
import asyncio
import ctypes as c
import struct
import time

EVENT_TAG = 0x504C4452
KEYS = {
    "backspace": 8, "tab": 9, "enter": 13, "return": 13, "shift": 16, "ctrl": 17, "control": 17,
    "alt": 18, "pause": 19, "capslock": 20, "esc": 27, "escape": 27, "space": 32, "pageup": 33,
    "pagedown": 34, "end": 35, "home": 36, "left": 37, "up": 38, "right": 39, "down": 40,
    "printscreen": 44, "insert": 45, "delete": 46, "del": 46, "win": 91, "meta": 91, "windows": 91,
    "menu": 93, "numlock": 144, "scrolllock": 145, "minus": 189, "-": 189, "=": 187, "equals": 187,
    "comma": 188, "period": 190, "slash": 191, "backslash": 220, "semicolon": 186, "grave": 192,
    **{f"f{i}": 111+i for i in range(1, 25)},
    **{key: ord(key.upper()) for key in "abcdefghijklmnopqrstuvwxyz0123456789"},
}
EXTENDED = {*range(33, 41), 44, 45, 46, 91, 93, 144}
BUTTONS = {"left": (2, 4), "right": (8, 16), "middle": (32, 64)}


def vk(key):
    return KEYS[key.lower().replace("_", "").removeprefix("arrow")]


class Mouse(c.Structure):
    _fields_ = [("dx", c.c_int32), ("dy", c.c_int32), ("mouseData", c.c_uint32),
                ("dwFlags", c.c_uint32), ("time", c.c_uint32), ("dwExtraInfo", c.c_size_t)]


class Keyboard(c.Structure):
    _fields_ = [("wVk", c.c_uint16), ("wScan", c.c_uint16), ("dwFlags", c.c_uint32),
                ("time", c.c_uint32), ("dwExtraInfo", c.c_size_t)]


class Record(c.Union):
    _fields_ = [("mi", Mouse), ("ki", Keyboard)]


class Input(c.Structure):
    _fields_ = [("type", c.c_uint32), ("data", Record)]


def keyboard(code, up=False, unicode=False):
    flags = (4 if unicode else int(code in EXTENDED)) | (2 if up else 0)
    key, scan = (0, code) if unicode else (code, 0)
    return Input(1, Record(ki=Keyboard(key, scan, flags, 0, EVENT_TAG)))


def mouse(flags, x=0, y=0, data=0):
    return Input(0, Record(mi=Mouse(x, y, data, flags, 0, EVENT_TAG)))


def absolute(value, origin, size):
    return min(65535, max(0, int((value - origin + .5) * 65536 / size)))


class Injector:
    def __init__(self, user=None):
        self.user = user or c.WinDLL("user32", use_last_error=True)
        self.user.GetSystemMetrics.argtypes = [c.c_int]
        self.user.GetSystemMetrics.restype = c.c_int
        self.user.SendInput.argtypes = [c.c_uint, c.POINTER(Input), c.c_int]
        self.user.SendInput.restype = c.c_uint

    def send(self, record):
        if self.user.SendInput(1, c.byref(record), c.sizeof(Input)) != 1:
            raise OSError("Input refused")

    def move(self, x, y):
        metric = self.user.GetSystemMetrics
        # Absolute virtual desktop, including monitors left of or above the primary.
        self.send(mouse(0xC001, absolute(x, metric(76), metric(78)), absolute(y, metric(77), metric(79))))


class Actions:
    def __init__(self, geometry, injector, delay=asyncio.sleep, clock=time.monotonic):
        self.geometry, self.injector, self.delay = geometry, injector, delay
        self.clock = clock
        self.held = {}

    def down(self, identity, down, up):
        if identity not in self.held:
            self.injector.send(down)
            self.held[identity] = up

    def release(self, identity):
        if identity in self.held:
            try:
                self.injector.send(self.held[identity])
            except OSError:
                # A refused SendInput inserted zero records. Retry only the missing up.
                self.injector.send(self.held[identity])
            del self.held[identity]

    def release_all(self):
        failure = None
        for key in reversed(tuple(self.held)):
            try:
                self.release(key)
            except OSError as exc:
                failure = exc
        if failure:
            raise failure

    def chord(self, verb, name):
        codes = [vk(key) for key in name.split("+")] if verb == "press" else [vk(name)]
        if verb == "release":
            self.release(codes[0])
            return
        previous = set(self.held)
        for code in codes:
            self.down(code, keyboard(code), keyboard(code, True))
        if verb == "press":
            for code in reversed(codes):
                if code not in previous:
                    self.release(code)

    def button(self, name):
        down, up = BUTTONS[name]
        self.down(name, mouse(down), mouse(up))

    async def execute_visible(self, verb, args, avoid, pointer):
        physical = self.geometry.physical
        if verb == "drag":
            avoid(physical(args["x1"], args["y1"]), physical(args["x2"], args["y2"]))
        elif verb in ("click", "double", "scroll", "move"):
            point = (physical(args["x"], args["y"]) if "x" in args
                     else pointer())
            avoid(point)
        await self.execute(verb, args)

    async def execute(self, verb, args):
        try:
            await self._act(verb, args)
        except (Exception, asyncio.CancelledError):
            self.release_all()
            raise

    async def type_text(self, text):
        # The server splits long directives before dispatch. Reject oversized
        # commands before inserting a prefix that cannot be acknowledged in time.
        if len(text) > 250:
            raise ValueError("Expected at most 250 characters per typing command")
        interval = .010
        start = self.clock()
        async with asyncio.timeout(7):
            for index, char in enumerate(text, 1):
                for (unit,) in struct.iter_unpack("<H", char.encode("utf-16-le")):
                    self.down("unicode", keyboard(unit, unicode=True), keyboard(unit, True, True))
                    self.release("unicode")
                remaining = start + index * interval - self.clock()
                await self.delay(min(interval, max(0, remaining)))

    async def _act(self, verb, a):
        if verb in ("press", "hold", "release"):
            self.chord(verb, a["key"])
        elif verb == "wait":
            await self.delay(a["ms"] / 1000)
        elif verb == "type":
            await self.type_text(a["text"])
        elif verb == "drag":
            x, y = self.geometry.physical(a["x1"], a["y1"])
            end_x, end_y = self.geometry.physical(a["x2"], a["y2"])
            self.injector.move(x, y)
            self.button("left")
            for i in range(1, 13):
                await self.delay(.012)
                self.injector.move(round(x + (end_x-x)*i/12), round(y + (end_y-y)*i/12))
            self.release("left")
        elif verb in ("move", "click", "double", "scroll"):
            if verb == "move" or "x" in a or "y" in a:
                self.injector.move(*self.geometry.physical(a["x"], a["y"]))
            if verb == "scroll":
                for axis, flag in (("dx", 0x1000), ("dy", 0x800)):
                    if a.get(axis):
                        self.injector.send(mouse(flag, data=a[axis]*120))
            elif verb != "move":
                button = a.get("button", "left")
                self.button(button)
                self.release(button)
                if verb == "double":
                    await self.delay(.065)
                    self.button(button)
                    self.release(button)
        else:
            raise ValueError("Unknown input command")
