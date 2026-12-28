"""Read-only UI Automation snapshot of the foreground window, in screenshot pixels.
Filtering and mapping are pure Python over duck-typed nodes; only `drive_uia_com` touches COM.
"""
import asyncio
import json
import os
import sys
import threading
import time
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass

from .drive_uia_jobs import job_queue
from .drive_uia_rank import (  # noqa: F401 - the ranking names stay importable from here
    CONTAINERS, INTERACTIVE, MAX_CHROME, MIN_CHROME, MIN_PAGE, Visit, address_bar, bare, popup_flags,
    prioritise, prioritise_native)

NOT_WINDOWS = "UI Automation is only available on Windows"
READ_FAILED = "Could not read UI elements"
TYPES = {50000: "Button", 50002: "CheckBox", 50003: "ComboBox", 50004: "Edit", 50005: "Hyperlink",
         50007: "ListItem", 50008: "List", 50009: "Menu", 50011: "MenuItem", 50013: "RadioButton",
         50015: "Slider", 50019: "TabItem", 50020: "Text", 50023: "Tree", 50024: "TreeItem", 50025: "Custom",
         50026: "Group", 50028: "DataGrid", 50029: "DataItem", 50030: "Document", 50032: "Window",
         50033: "Pane", 50034: "Header", 50036: "Table", 50037: "TitleBar"}
LABELS = {"Text", "Header", "TitleBar"}
# Scrolling viewports: UIA often reports IsOffscreen=False for children scrolled outside them, so a
# descendant is clipped to the container's rect (plus any non-root Window, i.e. a dialog).
CLIP_CONTAINERS = {"Document", "List", "Menu", "Tree", "DataGrid", "Table"}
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


def intersect(a, b):
    return max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])


def monitor_rect(geometry):
    return (geometry.monitor_left, geometry.monitor_top, geometry.monitor_left + geometry.monitor_width,
            geometry.monitor_top + geometry.monitor_height)


def box(geometry, rect, clip=None):
    """Clip a physical rect to the viewport (default: the captured monitor) and map it to screenshot
    pixels. Fully scrolled-out or sliver (< 2px) results are None; the click center is in the visible part."""
    left, top, right, bottom = intersect(rect, clip or monitor_rect(geometry))
    if right - left < 2 or bottom - top < 2:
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


def element(node, role, geometry, crop, clip=None):
    mapped = box(geometry, node.rect, clip)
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


def collect(root, geometry, crop, deadline, *, popups=False):
    """Breadth-first walk with node and time caps, carrying each container's viewport down to its
    descendants. Returns ([(item, in_dialog, in_page)], has_document, truncated); with `popups`, each
    entry also ends with in_popup."""
    screen = monitor_rect(geometry)
    queue = deque([(root, screen, screen, False, False, -1)])
    visits, found, document, truncated = [], [], False, root.cut
    while queue and len(visits) < MAX_NODES and (deadline is None or time.monotonic() <= deadline):
        node, clip, unmenued, dialog, page, parent = queue.popleft()
        role = TYPES.get(node.control_type)
        window = role == "Window" and node is not root
        inner, rect = clip, node.rect
        if role == "Menu":  # a submenu opens beside its parent menu: only the other viewports clip it
            inner = unmenued
        # A wrapper with an empty rect must not hide children that do have real rects.
        if (role in CLIP_CONTAINERS or window) and rect[2] > rect[0] and rect[3] > rect[1]:
            inner = intersect(inner, rect)
            unmenued = unmenued if role == "Menu" else intersect(unmenued, rect)
        document, truncated = document or role == "Document", truncated or node.cut
        dialog, page = dialog or window, page or role == "Document"
        queue.extend((child, inner, unmenued, dialog, page, len(visits)) for child in node.children)
        item = element(node, role, geometry, None, clip) if role else None
        if item and in_crop(crop, item["x"], item["y"], item["w"], item["h"]):
            found.append((len(visits), item, dialog, page))
        # Recorded before the crop, so zooming in does not make a page wrapper look like a small popover.
        visits.append(Visit(parent, role, node.focused, node.expand, node.cut, item is not None))
    for *_, parent in queue:  # left unwalked by a cap
        if parent >= 0:
            visits[parent].cut = True
    flags = popup_flags(visits) if popups else []
    entries = [(item, d, p, *flags[n:n + 1]) for n, item, d, p in found]
    return entries, document, truncated or bool(queue)


def budget(items, limit, protected=frozenset(), soft=frozenset()):
    """Keep items in order under the element and byte caps. Protected (focused) items are never
    displaced; a soft item is placed ahead of ordinary chrome and is not stopped by an earlier overflow."""
    cost = [len(json.dumps(dict(i, id=999))) + 2 for i in items]
    left_n = sum(1 for i in items if id(i) in protected)
    left_b = sum(c for c, i in zip(cost, items, strict=True) if id(i) in protected)
    kept, size, full, cap = [], 2, False, MAX_BYTES - ENVELOPE
    for item, c in zip(items, cost, strict=True):
        if id(item) in protected:
            left_n, left_b = left_n - 1, left_b - c
            ok = len(kept) < limit and size + c <= cap
        else:
            ok = len(kept) + 1 + left_n <= limit and size + c + left_b <= cap
            if id(item) not in soft:
                ok, full = ok and not full, full or not ok
        if ok:
            kept.append(item)
            size += c
    for n, item in enumerate(kept, 1):
        item["id"] = n
    return kept, len(kept) < len(items)


def snapshot(root, geometry, *, max_elements=120, crop=None, deadline=None):
    """Viewport-clipped element list, open popups and page content first, under node, time and byte caps:
    (elements, truncated)."""
    limit = max(1, min(250, max_elements)) if type(max_elements) is int else 120
    found, document, truncated = collect(root, geometry, crop_rect(crop, geometry), deadline, popups=True)
    if document:
        items, protected, soft, capped = prioritise(found, limit)
    else:
        (items, protected), soft, capped = prioritise_native(found), frozenset(), False
    elements, dropped = budget(items, limit, protected, soft)
    return elements, truncated or capped or dropped


def read_foreground_elements(geometry, *, max_elements=120, crop=None, timeout_s=2.0, own_pid=None,
                             provider=None):
    """One snapshot of the foreground window. Never raises for an unreadable window."""
    if provider is None:
        if sys.platform != "win32":
            return {"ok": False, "error": NOT_WINDOWS}
        from .drive_uia_com import windows_provider as provider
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


class Worker:
    """One persistent daemon thread, at most one outstanding read: a hung COM call never starves the shared
    executor that encodes frames, and cannot block interpreter exit."""
    def __init__(self):
        self.job = self.jobs = None

    def submit(self, work):
        if self.job and not self.job.done():
            return None
        self.job = None  # stays free if the thread cannot start
        if self.jobs is None:
            jobs = job_queue()
            threading.Thread(target=self.run, args=(jobs,), daemon=True, name="uia-read").start()
            self.jobs = jobs
        self.job = Future()
        self.job.set_running_or_notify_cancel()  # running from the start, so a timeout cannot cancel it
        self.jobs.put((self.job, work))
        return self.job

    @staticmethod
    def run(jobs):
        while True:
            job, work = jobs.get()
            try:
                job.set_result(work())
            except BaseException as error:
                job.set_exception(error)
            del job, work  # an idle thread keeps no reply alive


WORKER = Worker()


async def wait(job):
    return await asyncio.wait_for(asyncio.wrap_future(job), REPLY_TIMEOUT)


async def reply(grant, message):
    """Answer one drive_uia_request; a failing or hung reader costs only this reply, never the grant."""
    crop = message.get("crop")
    crop = crop if isinstance(crop, dict) and all(type(crop.get(k)) is int for k in
                                                  ("x", "y", "width", "height")) else None
    geometry, count = grant.encoder.geometry, message.get("max_elements", 120)
    try:
        job = WORKER.submit(lambda: grant.drive.uia_reader(geometry, max_elements=count, crop=crop,
                                                           own_pid=os.getpid()))
        result = {"ok": False, "error": "UI Automation is still busy"} if job is None else await wait(job)
    except TimeoutError:
        result = {"ok": False, "error": "UI Automation did not answer in time"}
    except Exception:
        result = {"ok": False, "error": READ_FAILED}
    if grant.drive.active is grant:
        fields = fit(dict(type="drive_uia_result", session_id=grant.id,
                          req_id=str(message.get("req_id", ""))[:128], **result))
        await grant.drive.session.send(fields.pop("type"), **fields)
