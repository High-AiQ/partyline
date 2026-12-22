"""Fixed home-line desktop operations."""

from urllib.parse import quote

from ..desktop_drive_uia import budget_snapshot, compact_snapshot

OPERATIONS = {"desktop_request": "request", "desktop_drive": "drive", "desktop_look": "look",
              "desktop_act": "act", "desktop_release": "release"}
MIN_UIA_ELEMENTS_TO_OMIT_IMAGE = 3
UIA_IMAGE_OMITTED = "UIA controls returned; pass include_image=true or call desktop_look if you need pixels"


def tool_list():
    def tool(name, description, properties, required):
        return {"name": name, "description": description, "inputSchema": {
            "type": "object", "properties": properties, "required": required, "additionalProperties": False}}

    elements = {"include_elements": {"type": "boolean", "default": True, "description":
                "Windows UI Automation controls as compact one-line strings, "
                'Role "Name" (cx,cy) with exact click coordinates; pass false when you only need pixels.'},
                "max_elements": {"type": "integer", "minimum": 1, "maximum": 250, "default": 120}}
    return [
        tool("desktop_request", "Request exclusive desktop control and wait for private human approval.", {
            "reason": {"type": "string", "minLength": 1, "maxLength": 500},
            "device_id": {"type": "string"}}, ["reason"]),
        tool("desktop_drive", "Execute one instruction on your approved desktop. A person can interrupt.", {
            "instruction": {"type": "string", "minLength": 1, "maxLength": 4096},
            "timeout_s": {"type": "integer", "minimum": 1, "maximum": 600}}, ["instruction"]),
        tool("desktop_look", "See your approved desktop: UI Automation controls with text and exact "
             "(cx, cy) click coordinates, plus an optional screenshot. Also returns recent human clicks "
             "and chat. Prefer a tight crop={x,y,width,height} around the window, form, table or region "
             "you are inspecting instead of a full-screen screenshot: fewer image tokens and sharper "
             "small text. Pass include_image=false when the UIA elements already give the text and "
             "(cx, cy) click coordinates you need. Read-only.", {
                 "crop": {"type": "object", "description":
                     "Crop the screenshot to {x, y, width, height} around just the relevant window, form, "
                     "table or region. Preferred over a full-screen screenshot: saves image tokens and "
                     "keeps small text sharp.", "properties": {
                     "x": {"type": "integer", "minimum": 0}, "y": {"type": "integer", "minimum": 0},
                     "width": {"type": "integer", "minimum": 1}, "height": {"type": "integer", "minimum": 1}},
                     "required": ["x", "y", "width", "height"], "additionalProperties": False},
                 "include_image": {"type": "boolean", "default": True, "description":
                     "Attach a screenshot (default true). Pass false once you know the layout and only "
                     "need updated UIA control text/coordinates (saves tokens)."},
                 **elements}, []),
        tool("desktop_act", "Batch up to 12 related desktop steps (e.g. click, select-all, type_text, "
             "Tab, click) in one call instead of one action per turn. All steps are validated first, "
             "then run in order before looking. By default (include_image omitted), returns UIA controls "
             "without re-attaching a screenshot when UIA controls are available (falls back to attaching "
             "the screenshot on canvas/game/non-UIA screens); pass include_image=true to force pixels, "
             "include_image=false to skip pixels, or look_after=false between chained action batches. "
             "To verify a small region afterwards, prefer desktop_look(crop={x,y,width,height}) over "
             "a full-screen screenshot. "
             "Names: click, double_click, move, drag, scroll, type_text, press_key, hold_key, "
             "release_key, wait, key_burst, set_keys, move_relative, overlay, clear_overlay, say. "
             "A person can interrupt.", {
                 "actions": {"type": "array", "minItems": 1, "maxItems": 12, "description":
                     "Batch up to 12 related steps (e.g. click, select-all, type_text, Tab, click) "
                     "to run in order in one call instead of one action per turn.",
                     "items": {
                         "type": "object",
                         "properties": {"name": {"type": "string"}, "args": {"type": "object"}},
                         "required": ["name"], "additionalProperties": False}},
                 "look_after": {"type": "boolean", "default": True, "description":
                     "Inspect UIA controls/frame after the batch (default true). Pass false between "
                     "chained action batches to skip the intermediate look."},
                 "include_image": {"type": "boolean", "description":
                     "Omit to skip re-attaching a screenshot when UIA controls are available (falls back "
                     "to attaching pixels on canvas/game/non-UIA screens); pass true to force pixels or "
                     "false to skip pixels."},
                 "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 300},
                 **elements}, ["actions"]),
        tool("desktop_release", "Release your exclusive desktop grant.", {}, []),
    ]


MAX_IMAGE_BYTES = 1_300_000  # the MCP client caps a response at 2 MiB, base64 included


def call(client, name, args):
    path = f"/api/conversations/{quote(client.home, safe='')}/desktop/{OPERATIONS[name]}"
    if name == "desktop_drive":
        return client.request("POST", path, args, timeout=args.get("timeout_s", 240) + 10)
    if name in ("desktop_look", "desktop_act"):
        auto_omit = name == "desktop_act" and "include_image" not in args
        args = {**args, "max_image_bytes": MAX_IMAGE_BYTES, "compact": True}
        timeout = args.get("timeout_s", 60) + 15 if name == "desktop_act" else 30
        return with_image(client.request("POST", path, args, timeout=timeout),
                          auto_omit_image=auto_omit)
    return client.request("POST", path, args)


def _has_rich_uia(value):
    elements = value.get("elements")
    return (isinstance(elements, list)
            and len(elements) >= MIN_UIA_ELEMENTS_TO_OMIT_IMAGE
            and not value.get("elements_error"))


def with_image(value, *, auto_omit_image=False):
    """Hand the JPEG to the MCP server as an image block, keeping base64 out of the JSON text."""
    if isinstance(value, dict):
        image = value.pop("image_b64", None)
        compact_snapshot(value)
        budget_snapshot(value)
        if auto_omit_image and _has_rich_uia(value):
            value["image_omitted"] = UIA_IMAGE_OMITTED
            return value
        if isinstance(image, str) and image:
            value["_mcp_image"] = {"data": image, "mimeType": "image/jpeg"}
    return value
