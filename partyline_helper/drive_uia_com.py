"""The COM half of the UIA reader, imported only on Windows from a worker thread."""
import ctypes
import time
from collections import deque

from .drive_uia import CACHED, MAX_NODES, SUBTREE, Node


def open_automation(create, uia, deadline):
    """CUIAutomation8 implements IUIAutomation2, whose timeouts bound every cross-process call below.

    They are set before any fetch, and a failure to set them is an error, never a silent unbounded client.
    Only a missing class (Windows 7) falls back to the plain client.
    """
    try:
        automation = create(uia.CUIAutomation8, uia.IUIAutomation2)
    except Exception:
        return create(uia.CUIAutomation, uia.IUIAutomation)
    automation.ConnectionTimeout = automation.TransactionTimeout = max(
        100, int((deadline - time.monotonic()) * 1000))
    return automation


def fetch(automation, hwnd, deadline):
    """The window's whole control view in one cached cross-process call, as (title, root Node)."""
    cache = automation.CreateCacheRequest()
    for prop in CACHED:
        cache.AddProperty(prop)
    cache.TreeScope = SUBTREE
    cache.TreeFilter = automation.ControlViewCondition
    top = automation.ElementFromHandleBuildCache(hwnd, cache)
    return top.CachedName, convert(top, deadline)


def windows_provider(own_pid, deadline):  # pragma: no cover - needs a Windows desktop
    import comtypes
    import comtypes.client
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    hwnd = user32.GetForegroundWindow()
    pid = ctypes.c_ulong()
    if hwnd:
        user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    if not hwnd or (own_pid is not None and pid.value == own_pid):
        return None  # nothing focused, or the helper's own overlay
    comtypes.CoInitialize()
    try:
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as uia
        create = lambda cls, interface: comtypes.client.CreateObject(cls, interface=interface)  # noqa: E731
        title, root = fetch(open_automation(create, uia, deadline), hwnd, deadline)
        return title, pid.value, root
    finally:
        comtypes.CoUninitialize()


def convert(top, deadline):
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
