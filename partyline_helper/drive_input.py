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


def keyboard(code, up=False, unicode=False, scan=0):
    flags = (4 if unicode else int(code in EXTENDED)) | (2 if up else 0)
    key, scan = (0, code) if unicode else (code, scan)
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

        self.map_key = getattr(self.user, "MapVirtualKeyW", None)
        if self.map_key is not None:
            self.map_key.argtypes = [c.c_uint, c.c_uint]
            self.map_key.restype = c.c_uint

    def scan(self, code):
        return self.map_key(code, 0) if self.map_key else 0

    def send(self, record):
        if self.user.SendInput(1, c.byref(record), c.sizeof(Input)) != 1:
            raise OSError("Input refused")

    def move(self, x, y):
        metric = self.user.GetSystemMetrics
        # Absolute virtual desktop, including monitors left of or above the primary.
        self.send(mouse(0xC001, absolute(x, metric(76), metric(78)), absolute(y, metric(77), metric(79))))

    def move_relative(self, dx, dy):
        self.send(mouse(0x0001, dx, dy))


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

    def key_down(self, code):
        scan = self.injector.scan(code) if hasattr(self.injector, "scan") else 0
        scan = scan if isinstance(scan, int) else 0
        self.down(code, keyboard(code, scan=scan), keyboard(code, True, scan=scan))

    def chord(self, verb, name):
        codes = [vk(key) for key in name.split("+")]
        if verb == "release":
            for code in reversed(codes):
                self.release(code)
        else:
            for code in codes:
                self.key_down(code)

    async def tap(self, names, ms):
        codes = [vk(key) for name in names for key in name.split("+")]
        previous = set(self.held)
        try:
            for code in codes:
                self.key_down(code)
            if ms:
                await self.delay(ms / 1000)
        finally:
            for code in reversed(codes):
                if code not in previous:
                    self.release(code)

    def set_keys(self, names):
        if not isinstance(names, list) or len(names) > 8:
            raise ValueError("Expected at most eight keys")
        codes = [vk(name) for name in names]
        for code in tuple(self.held):
            if isinstance(code, int) and code not in codes:
                self.release(code)
        for code in codes:
            self.key_down(code)

    async def move_relative(self, dx, dy):
        dx, dy = (max(-4000, min(4000, int(v))) for v in (dx, dy))
        magnitude = max(abs(dx), abs(dy))
        steps = min(4, max(2, (magnitude + 79) // 80)) if magnitude > 80 else 1
        x = y = 0
        for i in range(1, steps + 1):
            nx, ny = round(dx * i / steps), round(dy * i / steps)
            self.injector.move_relative(nx - x, ny - y)
            x, y = nx, ny
            if i < steps:
                await self.delay(.008)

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
        if verb == "press":
            await self.tap([a["key"]], max(0, min(5000, int(a.get("ms", 35)))))
        elif verb in ("hold", "release"):
            self.chord(verb, a["key"])
        elif verb == "key_burst":
            await self.tap([a["key"]], max(10, min(2000, int(a["ms"]))))
        elif verb == "set_keys":
            self.set_keys(a["keys"])
        elif verb == "move_relative":
            await self.move_relative(a["dx"], a["dy"])
        elif verb == "game_tick":
            if "keys" in a:
                self.set_keys(a["keys"])
            if a.get("dx") or a.get("dy"):
                await self.move_relative(a.get("dx", 0), a.get("dy", 0))
            if a.get("button"):
                self.button(a["button"])
                self.release(a["button"])
            if a.get("tap"):
                await self.tap(a["tap"], max(0, min(5000, int(a.get("hold_ms", 35)))))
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
