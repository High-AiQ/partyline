"""Fixed home-line desktop operations."""

from urllib.parse import quote

from ..desktop_drive_uia import budget_snapshot

OPERATIONS = {"desktop_request": "request", "desktop_drive": "drive", "desktop_look": "look",
              "desktop_act": "act", "desktop_release": "release"}


def tool_list():
    def tool(name, description, properties, required):
        return {"name": name, "description": description, "inputSchema": {
            "type": "object", "properties": properties, "required": required, "additionalProperties": False}}

    elements = {"include_elements": {"type": "boolean", "default": True, "description":
                "Windows UI Automation controls with text and exact (cx, cy) click coordinates."},
                "max_elements": {"type": "integer", "minimum": 1, "maximum": 250, "default": 120}}
    return [
        tool("desktop_request", "Request exclusive desktop control and wait for private human approval.", {
            "reason": {"type": "string", "minLength": 1, "maxLength": 500},
            "device_id": {"type": "string"}}, ["reason"]),
        tool("desktop_drive", "Execute one instruction on your approved desktop. A person can interrupt.", {
            "instruction": {"type": "string", "minLength": 1, "maxLength": 4096},
            "timeout_s": {"type": "integer", "minimum": 1, "maximum": 600}}, ["instruction"]),
        tool("desktop_look", "See your approved desktop now: the current frame (an image), recent human "
             "clicks and chat. Optionally crop a region centred on x, y. Read-only.", {
                 "crop": {"type": "object", "properties": {
                     "x": {"type": "integer", "minimum": 0}, "y": {"type": "integer", "minimum": 0},
                     "width": {"type": "integer", "minimum": 1}, "height": {"type": "integer", "minimum": 1}},
                     "required": ["x", "y", "width", "height"], "additionalProperties": False},
                 "include_image": {"type": "boolean"}, **elements}, []),
        tool("desktop_act", "Run up to 12 desktop actions in order, then look. All are validated first. "
             "Names: click, double_click, move, drag, scroll, type_text, press_key, hold_key, "
             "release_key, wait, key_burst, set_keys, move_relative, overlay, clear_overlay, say. "
             "A person can interrupt.", {
                 "actions": {"type": "array", "minItems": 1, "maxItems": 12, "items": {
                     "type": "object", "properties": {"name": {"type": "string"}, "args": {"type": "object"}},
                     "required": ["name"], "additionalProperties": False}},
                 "look_after": {"type": "boolean"}, "include_image": {"type": "boolean"},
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
        args = {**args, "max_image_bytes": MAX_IMAGE_BYTES}
        timeout = args.get("timeout_s", 60) + 15 if name == "desktop_act" else 30
        return with_image(client.request("POST", path, args, timeout=timeout))
    return client.request("POST", path, args)



def with_image(value):
    """Hand the JPEG to the MCP server as an image block, keeping base64 out of the JSON text."""
    if isinstance(value, dict):
        image = value.pop("image_b64", None)
        budget_snapshot(value)
        if isinstance(image, str) and image:
            value["_mcp_image"] = {"data": image, "mimeType": "image/jpeg"}
    return value
