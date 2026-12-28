"""The COM half of the UIA reader, imported only on Windows from the persistent worker thread."""
import ctypes
import threading
import time
from collections import deque
from functools import cache

from .drive_uia import CACHED, CONTAINERS, MAX_NODES, SUBTREE, TYPES, Node

LOCAL = threading.local()  # COM objects belong to the thread that made them
# The listed roles whose controls can expose each cached pattern. Asking any other would only cost time on a
# large page; roles that `drive_uia.element` never lists are absent. An unnamed Text is listed by its value.
ROLES = {
    30045: {"Button", "ComboBox", "Edit", "Hyperlink", "ListItem", "Slider", "TreeItem", "DataItem",
            "Document", "Text", "Header", "TitleBar", "Custom", "Group", "Pane"},  # Value
    30086: {"Button", "CheckBox", "MenuItem", "ListItem", "TreeItem", "DataItem", "Custom"},  # Toggle
    30079: {"Button", "RadioButton", "ListItem", "TabItem", "MenuItem", "TreeItem", "DataItem",
            "Custom"},  # SelectionItem
    30070: {"Button", "CheckBox", "ComboBox", "Hyperlink", "ListItem", "TabItem", "MenuItem", "TreeItem",
            "DataItem", "Custom", "Group"},  # ExpandCollapse
}


def limit_calls(automation, deadline):
    """Bound every cross-process call below by the time this read has left."""
    automation.ConnectionTimeout = automation.TransactionTimeout = max(
        100, int((deadline - time.monotonic()) * 1000))


def open_automation(create, uia, deadline):
    """CUIAutomation8 implements IUIAutomation2, whose timeouts bound every cross-process call below.

    Supported Windows (10+) always has it. They are set before any fetch, and any activation or setter
    failure is an error, never a silent unbounded client.
    """
    automation = create(uia.CUIAutomation8, uia.IUIAutomation2)
    limit_calls(automation, deadline)
    return automation


def cache_request(automation):
    """What one fetch reads: the listed properties of the whole control view."""
    request = automation.CreateCacheRequest()
    for prop in CACHED:
        request.AddProperty(prop)
    request.TreeScope = SUBTREE
    request.TreeFilter = automation.ControlViewCondition
    return request


def fetch(automation, hwnd, deadline, request=None):
    """The window's whole control view in one cached cross-process call, as (title, root Node)."""
    request = cache_request(automation) if request is None else request
    top = automation.ElementFromHandleBuildCache(hwnd, request)
    return top.CachedName, convert(top, deadline)


def read_window(local, connect, hwnd, deadline):
    """Fetch through this thread's client, made on first use and dropped by any failure.

    `connect()` returns the COM factory and the UI Automation module, on a thread ready for COM.
    """
    client, local.client = getattr(local, "client", None), None  # kept again only once the read succeeds
    if client is None:
        automation = open_automation(*connect(), deadline)
        client = automation, cache_request(automation)
    else:
        limit_calls(client[0], deadline)
    read = fetch(client[0], hwnd, deadline, client[1])
    local.client = client
    return read


@cache
def automation_module():  # pragma: no cover - needs Windows
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient
    return UIAutomationClient


def connect_com():  # pragma: no cover - needs Windows
    import comtypes
    import comtypes.client
    if not getattr(LOCAL, "apartment", False):
        comtypes.CoInitialize()  # never undone: the worker thread lives as long as the helper
        LOCAL.apartment = True
    uia = automation_module()
    return (lambda cls, interface: comtypes.client.CreateObject(cls, interface=interface)), uia


def windows_provider(own_pid, deadline):  # pragma: no cover - needs a Windows desktop
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    hwnd = user32.GetForegroundWindow()
    pid = ctypes.c_ulong()
    if hwnd:
        user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    if not hwnd or (own_pid is not None and pid.value == own_pid):
        return None  # nothing focused, or the helper's own overlay
    title, root = read_window(LOCAL, connect_com, hwnd, deadline)
    return title, pid.value, root


def convert(top, deadline):
    """Cached COM elements to Nodes, breadth first, so no later property read crosses a process."""
    def cached(el, name, default):
        try:
            value = getattr(el, "Cached" + name)
        except Exception:
            return default
        return default if value is None else value

    def pattern(el, role, ident, kind):
        if role not in ROLES[ident]:
            return None
        try:  # ignoreDefault: an unsupported pattern yields a COM sentinel, not a made-up Off/0
            value = el.GetCachedPropertyValueEx(ident, True)
        except Exception:
            return None
        return value if type(value) is kind else None

    def make(el):
        secret = bool(cached(el, "IsPassword", True))  # an unreadable flag is treated as a password
        rect, control = cached(el, "BoundingRectangle", None), cached(el, "ControlType", 0)
        focused = bool(cached(el, "HasKeyboardFocus", False))
        focusable = bool(cached(el, "IsKeyboardFocusable", False))
        role = TYPES.get(control)
        if role in CONTAINERS and not (focused or focusable):
            role = None  # never listed, so its patterns are never shown
        return Node(control_type=control, name=cached(el, "Name", ""),
                    rect=(rect.left, rect.top, rect.right, rect.bottom) if rect else (0, 0, 0, 0),
                    enabled=bool(cached(el, "IsEnabled", True)), focused=focused, focusable=focusable,
                    offscreen=bool(cached(el, "IsOffscreen", False)), password=secret,
                    automation_id=cached(el, "AutomationId", ""),
                    value="" if secret else pattern(el, role, 30045, str) or "",
                    toggle=pattern(el, role, 30086, int), selected=pattern(el, role, 30079, bool),
                    expand=pattern(el, role, 30070, int))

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
