"""Read-only UI Automation snapshot of the foreground window, in screenshot pixels.
Filtering and mapping are pure Python over duck-typed nodes; only `windows_provider` touches COM.
"""
import asyncio
import json
import os
import sys
import time
from collections import deque
from dataclasses import dataclass

NOT_WINDOWS = "UI Automation is only available on Windows"
READ_FAILED = "Could not read UI elements"
TYPES = {50000: "Button", 50002: "CheckBox", 50003: "ComboBox", 50004: "Edit", 50005: "Hyperlink",
         50007: "ListItem", 50011: "MenuItem", 50013: "RadioButton", 50015: "Slider", 50019: "TabItem",
         50020: "Text", 50024: "TreeItem", 50025: "Custom", 50026: "Group", 50029: "DataItem",
         50030: "Document", 50033: "Pane", 50034: "Header", 50037: "TitleBar"}
INTERACTIVE = {"Button", "Edit", "ComboBox", "CheckBox", "RadioButton", "Hyperlink", "TabItem", "MenuItem",
               "ListItem", "Slider", "TreeItem", "DataItem", "Document"}
LABELS = {"Text", "Header", "TitleBar"}
CONTAINERS = {"Pane", "Group", "Custom"}
# UIA property ids fetched for the whole subtree in one cross-process call.
CACHED = (30001, 30003, 30005, 30008, 30009, 30010, 30011, 30019, 30022, 30045, 30070, 30079, 30086)
SUBTREE, MAX_NODES, MAX_TEXT, MAX_BYTES = 7, 2500, 200, 64 * 1024
REPLY_TIMEOUT = 4.0  # outer bound on the worker thread: reader timeout plus slack
ENVELOPE = 4096  # typical reply fields around the elements; fit() enforces the exact size
MIN_CROP = (160, 120)  # the server widens smaller zoom boxes to this, then clamps to the frame
EXPAND = {0: "collapsed", 1: "expanded", 2: "partial", 3: "leaf"}
TOGGLE = {0: "off", 1: "on", 2: "indeterminate"}


@dataclass
class Node:
    """What the filter needs from one UIA element; the COM reader fills it from cached properties."""
    control_type: int = 0
    name: str = ""
    rect: tuple = (0, 0, 0, 0)  # physical screen pixels: left, top, right, bottom
    enabled: bool = True
    focused: bool = False
    focusable: bool = False
    offscreen: bool = False
    password: bool = False
    automation_id: str = ""
    value: str = ""
    toggle: int | None = None
    selected: bool | None = None
    expand: int | None = None
    children: tuple = ()
    cut: bool = False  # the reader stopped before fetching everything below this node


def box(geometry, rect):
    """Clip a physical rect to the captured monitor and map it to screenshot pixels, or None."""
    left, top = max(rect[0], geometry.monitor_left), max(rect[1], geometry.monitor_top)
    right = min(rect[2], geometry.monitor_left + geometry.monitor_width)
    bottom = min(rect[3], geometry.monitor_top + geometry.monitor_height)
    if right <= left or bottom <= top or rect[2] <= rect[0] or rect[3] <= rect[1]:
        return None
    x0, y0 = geometry.jpeg(left, top)
    x1, y1 = geometry.jpeg(right - 1, bottom - 1)
    cx, cy = geometry.jpeg((left + right) // 2, (top + bottom) // 2)
    return x0, y0, max(1, x1 - x0 + 1), max(1, y1 - y0 + 1), cx, cy


def crop_rect(crop, geometry):
    """The region the server's zoom returns: widened to the minimum, then clamped inside the frame."""
    if not crop:
        return None
    w = max(min(MIN_CROP[0], geometry.width), min(crop["width"], geometry.width))
    h = max(min(MIN_CROP[1], geometry.height), min(crop["height"], geometry.height))
    cx, cy = max(0, min(crop["x"], geometry.width - 1)), max(0, min(crop["y"], geometry.height - 1))
    left, top = max(0, min(cx - w // 2, geometry.width - w)), max(0, min(cy - h // 2, geometry.height - h))
    return left, top, left + w, top + h


def in_crop(rect, x, y, w, h):
    return not rect or (x < rect[2] and x + w > rect[0] and y < rect[3] and y + h > rect[1])


def element(node, role, geometry, crop):
    mapped = box(geometry, node.rect)
    if node.offscreen or not mapped or not in_crop(crop, *mapped[:4]):
        return None
    name = (node.name or "")[:MAX_TEXT]
    value = None if node.password else (str(node.value or "")[:MAX_TEXT] or None)
    # Interactive controls, labelled text and focusable containers; empty decorative containers are dropped.
    labelled = role in LABELS and (name or value)
    if not (role in INTERACTIVE or labelled or (role in CONTAINERS and (node.focusable or node.focused))):
        return None
    x, y, w, h, cx, cy = mapped
    item = {"role": role, "name": name, "cx": cx, "cy": cy, "x": x, "y": y, "w": w, "h": h,
            "enabled": bool(node.enabled), "focused": bool(node.focused)}
    if node.password:
        item["password"] = True
    elif value:
        item["value"] = value
    if node.automation_id:
        item["automation_id"] = node.automation_id[:MAX_TEXT]
    if node.toggle in TOGGLE:
        item["toggle"] = TOGGLE[node.toggle]
    if node.selected:
        item["selected"] = True
    if node.expand in EXPAND and node.expand != 3:
        item["expand"] = EXPAND[node.expand]
    return item


def snapshot(root, geometry, *, max_elements=120, crop=None, deadline=None):
    """Breadth-first walk with node and time caps. Returns (elements, truncated)."""
    limit = max(1, min(250, max_elements)) if type(max_elements) is int else 120
    crop = crop_rect(crop, geometry)
    elements, size = [], 2
    queue, seen = deque([root]), 0
    truncated = root.cut
    while queue:
        node = queue.popleft()
        seen += 1
        if seen > MAX_NODES or (deadline is not None and time.monotonic() > deadline):
            return elements, True
        queue.extend(node.children)
        truncated = truncated or node.cut
        role = TYPES.get(node.control_type)
        item = role and element(node, role, geometry, crop)
        if not item:
            continue
        item["id"] = len(elements) + 1
        cost = len(json.dumps(item)) + 2
        if len(elements) >= limit or size + cost > MAX_BYTES - ENVELOPE:
            return elements, True
        elements.append(item)
        size += cost
    return elements, truncated


def read_foreground_elements(geometry, *, max_elements=120, crop=None, timeout_s=2.0, own_pid=None,
                             provider=None):
    """One snapshot of the foreground window. Never raises for an unreadable window."""
    if provider is None:
        if sys.platform != "win32":
            return {"ok": False, "error": NOT_WINDOWS}
        provider = windows_provider
    deadline = time.monotonic() + timeout_s
    read = provider(own_pid, deadline)
    if read is None:
        return {"ok": True, "window": None, "elements": [], "truncated": False}
    title, pid, root = read
    elements, truncated = snapshot(root, geometry, max_elements=max_elements, crop=crop, deadline=deadline)
    return {"ok": True, "window": {"title": (title or "")[:MAX_TEXT], "pid": pid}, "elements": elements,
            "truncated": truncated}


def fit(fields):
    """Drop trailing elements until the exact serialized reply (as session.send writes it) fits."""
    size = len(json.dumps(fields))
    while size > MAX_BYTES and fields.get("elements"):
        size -= len(json.dumps(fields["elements"].pop())) + 2
        fields["truncated"] = True
    return fields


async def wait(work):
    return await asyncio.wait_for(work, REPLY_TIMEOUT)


async def reply(grant, message):
    """Answer one drive_uia_request; a failing or hung reader costs only this reply, never the grant."""
    crop = message.get("crop")
    crop = crop if isinstance(crop, dict) and all(type(crop.get(k)) is int for k in
                                                  ("x", "y", "width", "height")) else None
    try:
        result = await wait(asyncio.to_thread(
            grant.drive.uia_reader, grant.encoder.geometry, max_elements=message.get("max_elements", 120),
            crop=crop, own_pid=os.getpid()))
    except TimeoutError:
        result = {"ok": False, "error": "UI Automation did not answer in time"}
    except Exception:
        result = {"ok": False, "error": READ_FAILED}
    if grant.drive.active is grant:
        fields = fit(dict(type="drive_uia_result", session_id=grant.id,
                          req_id=str(message.get("req_id", ""))[:128], **result))
        await grant.drive.session.send(fields.pop("type"), **fields)


def windows_provider(own_pid, deadline):  # pragma: no cover - needs a Windows desktop
    """Fetch the foreground window's whole control tree in one cached COM call."""
    import ctypes
    import comtypes
    import comtypes.client
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    hwnd = user32.GetForegroundWindow()
    pid = ctypes.c_ulong()
    if hwnd:
        user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    if not hwnd or (own_pid is not None and pid.value == own_pid):
        return None
    comtypes.CoInitialize()
    try:
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as uia
        automation = comtypes.client.CreateObject(uia.CUIAutomation, interface=uia.IUIAutomation)
        try:  # bound each cross-process call by what is left of the budget (Windows 8+)
            limits = automation.QueryInterface(uia.IUIAutomation2)
            left = max(100, int((deadline - time.monotonic()) * 1000))
            limits.ConnectionTimeout = limits.TransactionTimeout = left
        except Exception:
            pass  # older Windows: the reply timeout still releases the caller
        cache = automation.CreateCacheRequest()
        for prop in CACHED:
            cache.AddProperty(prop)
        cache.TreeScope = SUBTREE
        cache.TreeFilter = automation.ControlViewCondition
        top = automation.ElementFromHandleBuildCache(hwnd, cache)
        return top.CachedName, pid.value, convert(top, deadline)
    finally:
        comtypes.CoUninitialize()


def convert(top, deadline):  # pragma: no cover - needs a Windows desktop
    """Cached COM elements to Nodes, breadth first, so no later property read crosses a process."""
    def cached(el, name, default):
        try:
            value = getattr(el, "Cached" + name)
        except Exception:
            return default
        return default if value is None else value

    def pattern(el, ident, kind):
        try:  # ignoreDefault: an unsupported pattern yields a COM sentinel, not a made-up Off/0
            value = el.GetCachedPropertyValueEx(ident, True)
        except Exception:
            return None
        return value if type(value) is kind else None

    def make(el):
        secret = bool(cached(el, "IsPassword", True))  # an unreadable flag is treated as a password
        rect = cached(el, "BoundingRectangle", None)
        return Node(control_type=cached(el, "ControlType", 0), name=cached(el, "Name", ""),
                    rect=(rect.left, rect.top, rect.right, rect.bottom) if rect else (0, 0, 0, 0),
                    enabled=bool(cached(el, "IsEnabled", True)),
                    focused=bool(cached(el, "HasKeyboardFocus", False)),
                    focusable=bool(cached(el, "IsKeyboardFocusable", False)),
                    offscreen=bool(cached(el, "IsOffscreen", False)), password=secret,
                    automation_id=cached(el, "AutomationId", ""),
                    value="" if secret else pattern(el, 30045, str) or "",
                    toggle=pattern(el, 30086, int), selected=pattern(el, 30079, bool),
                    expand=pattern(el, 30070, int))

    root = make(top)
    pending = deque([(top, root)])
    visited = 1  # the root counts against the node cap
    while pending:
        el, node = pending.popleft()
        try:
            kids = el.GetCachedChildren()
            count = kids.Length if kids else 0
        except Exception:
            continue
        children = []
        for i in range(count):
            if visited >= MAX_NODES or time.monotonic() > deadline:
                node.cut = True
                break
            child_el = kids.GetElement(i)
            child = make(child_el)
            children.append(child)
            pending.append((child_el, child))
            visited += 1
        node.children = tuple(children)
    return root
