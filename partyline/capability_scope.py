"""Which lines' MCP capabilities a screen or window event can change."""

from .hierarchy import descendants
from .screen_device_access import standing_lines
from .screen_grants import device_grants


def with_subtrees(db, conv_ids) -> set[str]:
    """Lines and everything below them: window access and grants inherit down the tree."""
    lines = {ident for ident in conv_ids if ident}
    for ident in list(lines):
        lines.update(descendants(db, ident))
    return lines


def device_lines(hub, device) -> set[str]:
    """The lines whose screen, window or standing access depends on this device.

    Its person-approved subtrees, the subtrees of lines holding one of its window grants, and
    the line its share is on. Anything else cannot see this device in its capabilities.
    """
    db = hub.runtime.db
    lines = set(standing_lines(db, device))
    lines.update(row["conv_id"] for row in device_grants(db, device["id"]))
    lines = with_subtrees(db, lines)
    lines.update(share.conv_id for share in hub.shares.values() if share.device_id == device["id"])
    return lines


def bump_lines(runtime, conv_ids) -> None:
    """Wake only the processes on these lines; with nothing to scope by, wake everyone."""
    if versions := getattr(runtime, "capability_versions", None):
        versions.bump_lines(conv_ids)


def device_moved(hub, device, before=None) -> None:
    """A computer connected or left: wake its lines, unless a reconnect changed nothing they see."""
    if before is None or before.get("window_access_enabled") != device.get("window_access_enabled"):
        bump_lines(hub.runtime, device_lines(hub, device))
