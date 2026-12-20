"""Paired devices and walkthrough state delivered to each chat socket."""

from .op_timing import pushed
from .helper_release import update_available


def owner_devices(hub, owner_id):
    rows = hub.runtime.db._exec(
        "SELECT id,name,os,created_at FROM screen_devices WHERE owner_id=? "
        "AND revoked_at IS NULL ORDER BY created_at", (owner_id,)).fetchall()
    devices = []
    for row in rows:
        item = dict(row)
        online = hub.devices.get(item["id"])
        preference = hub.runtime.db._exec("SELECT enabled FROM screen_helper_preferences WHERE device_id=?",
                                          (item["id"],)).fetchone()
        item["auto_update"] = bool(preference and preference["enabled"])
        item["updating"] = bool(getattr(hub, "updates", None) and hub.updates.paused(item["id"]))
        item.update(online=online is not None, monitors=online["monitors"] if online else [],
                    helper_version=online["helper_version"] if online else None,
                    update_available=bool(online) and update_available(online["helper_version"]))
        devices.append(item)
    return devices


def snapshot(hub, owner_id, conv_id, state=None):
    devices = state if state is not None else owner_devices(hub, owner_id)
    share = hub.shares.get(conv_id)
    device = hub.devices.get(share.device_id) if share else None
    return {"type": "screen_snapshot", "devices": devices,
            "share": hub._share_view(share, device)["share"] if share and device else None}


async def send_snapshot(runtime, ws, conv_id):
    hub = getattr(runtime, "screen_hub", None)
    owner_id = getattr(ws, "screen_owner_id", None)
    if hub is not None and owner_id is not None:
        await pushed("screen", ws.send_json(snapshot(hub, owner_id, conv_id)))
        if drive := getattr(hub, "drive", None):
            state = drive.status(owner_id)
            if state.devices or state.active or state.pending:
                await pushed("screen", ws.send_json(state.model_dump()))
