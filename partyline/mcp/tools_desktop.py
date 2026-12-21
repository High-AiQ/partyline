"""Fixed home-line desktop operations."""

from urllib.parse import quote

OPERATIONS = {"desktop_request": "request", "desktop_drive": "drive", "desktop_release": "release"}


def tool_list():
    def tool(name, description, properties, required):
        return {"name": name, "description": description, "inputSchema": {
            "type": "object", "properties": properties, "required": required, "additionalProperties": False}}

    return [
        tool("desktop_request", "Request exclusive desktop control and wait for private human approval.", {
            "reason": {"type": "string", "minLength": 1, "maxLength": 500},
            "device_id": {"type": "string"}}, ["reason"]),
        tool("desktop_drive", "Execute one instruction on your approved desktop. A person can interrupt.", {
            "instruction": {"type": "string", "minLength": 1, "maxLength": 4096},
            "timeout_s": {"type": "integer", "minimum": 1, "maximum": 600}}, ["instruction"]),
        tool("desktop_release", "Release your exclusive desktop grant.", {}, []),
    ]


def call(client, name, args):
    path = f"/api/conversations/{quote(client.home, safe='')}/desktop/{OPERATIONS[name]}"
    if name == "desktop_drive":
        return client.request("POST", path, args, timeout=args.get("timeout_s", 240) + 10)
    return client.request("POST", path, args)
