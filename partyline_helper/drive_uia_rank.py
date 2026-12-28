"""Which UI elements come first when a snapshot has more than it can send.
Pure Python over the walk's records and items; `drive_uia` collects them and applies the final caps.
"""
from dataclasses import dataclass

INTERACTIVE = {"Button", "Edit", "ComboBox", "CheckBox", "RadioButton", "Hyperlink", "TabItem", "MenuItem",
               "ListItem", "Slider", "TreeItem", "DataItem", "Document"}
CONTAINERS = {"Pane", "Group", "Custom"}
OPTIONS = {"ListItem", "MenuItem"}
MIN_CHROME, MAX_CHROME, MIN_PAGE = 5, 15, 5  # chrome kept beside page content; below MIN_PAGE it is uncapped
POPUP_CONTAINER_MAX = 60  # a generic container listing more than this is a page wrapper, not a popover
EXPANDED = 1  # UIA ExpandCollapseState_Expanded


@dataclass
class Visit:
    """One walked node, listed or not: a focused List or a popover Pane is often never listed itself."""
    parent: int  # index of the parent's visit, -1 for the root
    role: str | None
    focused: bool = False
    expand: int | None = None
    cut: bool = False  # something below it was not walked, so its size is only a lower bound
    listed: bool = False


def popup_flags(visits):
    """For each visit, whether it belongs to an open popup: a menu, an expanded combo box, a list holding
    the focus, or a small container holding both the focus and options. Parents precede their children."""
    count = len(visits)
    size = [int(v.listed) for v in visits]
    unbounded = [v.cut or v.role == "Document" for v in visits]
    focus, option = [False] * count, [False] * count  # strictly below the node
    for n in range(count - 1, 0, -1):
        visit, up = visits[n], visits[n].parent
        size[up] += size[n]
        unbounded[up] |= unbounded[n]
        focus[up] |= focus[n] or visit.focused
        option[up] |= option[n] or (visit.listed and visit.role in OPTIONS)
    inside = []  # popup subtrees
    for n, visit in enumerate(visits):
        inside.append(
            (n > 0 and inside[visit.parent])
            or visit.role == "Menu"
            or (visit.role == "ComboBox" and visit.expand == EXPANDED)
            or (visit.role == "List" and (visit.focused or focus[n]))
            or (n > 0 and visit.role in CONTAINERS and focus[n] and option[n] and not unbounded[n]
                and size[n] <= POPUP_CONTAINER_MAX))
    return [flag or visit.role == "MenuItem" for flag, visit in zip(inside, visits, strict=True)]


def split(found):
    """Walk entries (item, in_dialog, in_page[, in_popup]) as (dialog, popup, rest), each in walk order;
    popup and rest are (item, in_page) pairs."""
    dialog, popup, rest = [], [], []
    for item, in_dialog, in_page, *in_popup in found:
        if in_dialog:
            dialog.append(item)
        else:
            (popup if any(in_popup) else rest).append((item, in_page))
    return dialog, popup, rest


def bare(url):
    url = str(url or "").strip().lower().removeprefix("https://").removeprefix("http://")
    return url.removeprefix("www.").rstrip("/")


def address_bar(chrome, page):
    """The chrome Edit showing the page's address, else the widest chrome Edit; None without one."""
    edits = [n for n, i in enumerate(chrome) if i["role"] == "Edit"]
    urls = {bare(i.get(k)) for i in page if i["role"] == "Document" for k in ("value", "name")} - {""}
    shown = [n for n in edits if bare(chrome[n].get("value")) in urls]
    return shown[0] if shown else max(edits, key=lambda n: chrome[n]["w"], default=None)


def prioritise(found, limit):
    """For a browser (a Document exists): dialogs, open popups, then page content, then the focused control
    and the address bar, then a capped slice of the rest of the chrome.
    Returns (items, protected, soft, dropped_by_cap)."""
    dialog, popups, rest = split(found)
    popup = [i for i, _ in popups]
    page = [i for i, p in rest if p]
    chrome = [i for i, p in rest if not p]
    room = max(0, limit - len(dialog) - len(popup) - len(page))
    controls = sum(1 for i in page + [i for i, p in popups if p]
                   if i["role"] in INTERACTIVE and i["role"] != "Document")
    allowed = room if controls < MIN_PAGE else min(room, MAX_CHROME, max(MIN_CHROME, limit // 4))
    must = {n for n, i in enumerate(chrome) if i["focused"]}
    bar = address_bar(chrome, page)
    soft = {bar} if bar is not None and bar not in must and allowed > len(must) else set()
    keep = must | soft
    for n in range(len(chrome)):
        if len(keep) < allowed:
            keep.add(n)
    front = sorted(must) + sorted(soft)  # focus first; the bar only takes space left after both
    ordered = [chrome[n] for n in front] + [c for n, c in enumerate(chrome) if n in keep - set(front)]
    items = dialog + popup + page + ordered
    protected = {id(i) for i in items if i["focused"]}
    return items, protected, {id(chrome[n]) for n in soft}, len(keep) < len(chrome)


def prioritise_native(found):
    """For a native app: dialogs, open popups, then everything else in walk order. The focus is protected
    only from promoted items; without any, the list stays a plain walk-order prefix.
    Returns (items, protected)."""
    dialog, popups, rest = split(found)
    front = dialog + [i for i, _ in popups]
    items = front + [i for i, _ in rest]
    return items, {id(i) for i in items if i["focused"]} if front else frozenset()
