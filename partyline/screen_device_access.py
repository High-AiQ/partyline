"""Online helpers owned by people who can read a line."""

from .auth_guard import Principal
from .machine_scope import allows


def connected_device(device, socket, hello):
    """Merge the helper's authenticated hello with the paired device record."""
    return {**device, "socket": socket, "name": hello.device_name, "os": hello.os,
            "helper_version": hello.helper_version,
            "tools": hello.tools,
            "monitors": [item.model_dump() for item in hello.monitors]}


def line_devices(hub, conv_id: str, name: str | None = None, db=None) -> list[dict]:
    db = db or getattr(getattr(hub, "runtime", None), "db", None)
    if db is None:
        return []
    users = db._exec("SELECT id,handle FROM users").fetchall() if db.get_conversation(conv_id) else []
    owners = set()
    for row in users:
        handle = row["handle"] if "handle" in row.keys() else ""
        if allows(db, Principal(kind="user", user_id=row["id"], name=handle), conv_id, "read"):
            owners.add(row["id"])
    return [device for device in getattr(hub, "devices", {}).values()
            if device["owner_id"] in owners and (name is None or device["name"] == name)]
