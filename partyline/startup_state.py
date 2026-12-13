"""Explain an unplanned interruption at startup (finding 5.14 item 6).

Partyline's approved restarts come down gracefully through
``request_exit``; a host reboot or a crash does not. On the way out of an
orderly stop a small marker records the boot id and the time; the next
startup reads it, then unlinks it:

- marker present, same host boot → the stop was an orderly approved
  restart; nothing is posted.
- marker present, different boot → the host rebooted since the marker was
  written: partyline died with the host, which is unplanned.
- marker absent → unplanned — but not on the very first start after this
  feature deploys: the previous server wrote no marker, so the first run
  only records that the watch exists. Every later marker-less start is an
  unplanned stop.

The marker is keyed per instance — it sits next to that instance's
database — so a dev instance's orderly restart can never mask the LAN
instance's crash. After an unplanned stop, every line that had live
processes is told so, which processes were running, and that resumed
processes must not replay interrupted heavy work (GPU or Docker batches)
without a person's go-ahead. Every path is injectable: tests use temp
files and never the real ``/proc`` or home.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

from . import storage_sweep_state as sweeps
from .legacy_tmp import reap_legacy_temp
from .tmp_migration import reap_previous_tmp_root

logger = logging.getLogger(__name__)

LIVE = ("starting", "running")
WATCH_SETTING = "interruption_watch_seen"


def default_marker(db_path: str | None) -> str | None:
    """The marker sits next to the instance's database, keying it per instance."""
    return f"{db_path}.last-stop" if db_path else None


def boot_id(path: str | Path = "/proc/sys/kernel/random/boot_id") -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def write_orderly_marker(db_path: str | None, *,
                         marker_path: str | Path | None = None,
                         boot_id_path: str | Path = "/proc/sys/kernel/random/boot_id") -> None:
    """Record an orderly stop, for the next startup to recognise."""
    path = Path(marker_path) if marker_path else Path(default_marker(db_path) or "")
    if not str(path):
        return
    payload = {"boot": boot_id(boot_id_path), "at": time.time()}
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def take_marker(marker_path: str | Path) -> dict | None:
    """Read the marker and unlink it: every start consumes it exactly once."""
    path = Path(marker_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        path.unlink()
        return payload
    except (OSError, ValueError):
        return None


def interruption_state(marker: dict | None, *,
                       boot_id_path: str | Path = "/proc/sys/kernel/random/boot_id") -> dict:
    """Classify a consumed marker: ``orderly``, ``rebooted``, ``present``."""
    current = boot_id(boot_id_path)
    if marker is None:
        return {"orderly": False, "rebooted": False, "present": False}
    rebooted = bool(current) and marker.get("boot") != current
    return {"orderly": not rebooted, "rebooted": rebooted, "present": True}


def stale_live_rows(db) -> list[dict]:
    """Rows still marked live from before the stop, per line.

    Called before ``mark_stale_attachments`` flips them to exited. Partyline
    persists no mid-turn flag, so the notice says these processes *were
    running*, nothing stronger.
    """
    with db.lock:
        rows = db.conn.execute(
            "SELECT id,name,conv_id,status FROM attachments "
            "WHERE status IN ('starting','running') ORDER BY created_at,id"
        ).fetchall()
    return [dict(row) for row in rows]


def interruption_notice(state: dict, rows: list[dict], claims: list[dict] | None = None) -> dict[str, str]:
    """The per-line bodies for an unplanned stop; empty when it was orderly."""
    if state["orderly"] or (not rows and not claims):
        return {}
    reason = "the host rebooted" if state["rebooted"] else \
        "partyline stopped without reaching its orderly shutdown"
    per_line: dict[str, list[str]] = {}
    for row in rows:
        per_line.setdefault(row["conv_id"], []).append(f"@{row['name']}")
    held: dict[str, list[str]] = {}
    for claim in claims or []:
        conv_id = claim["holder_line"]
        per_line.setdefault(conv_id, [])
        held.setdefault(conv_id, []).append(
            f"{claim['name']} by @{claim['handle']} on «{claim['line_name']}» "
            f"(line {conv_id}; task note: {claim['note'] or 'none'})")
    return {
        conv_id: (
            f"⚠ the last partyline stop was unplanned: {reason}. "
            + (f"Processes that were running: {', '.join(names)}. " if names else "")
            + (f"Resource leases held: {'; '.join(held[conv_id])}. " if conv_id in held else "")
            +
            "Do not replay interrupted heavy work (GPU or Docker batches) "
            "without a person's go-ahead."
        )
        for conv_id, names in per_line.items()
    }


async def post_interruption_notices(runtime, *,
                                    marker_path: str | Path | None = None,
                                    boot_id_path: str | Path = "/proc/sys/kernel/random/boot_id") -> bool:
    """Consume the marker and post the notices for an unplanned stop.

    Returns True when a notice was posted. The very first start after this
    feature deploys stays silent: the previous server wrote no marker, and
    posting "unplanned" to every line for that would be the bug finding
    5.14 item 6 warns about.
    """
    from .system_notice import post_system_notice

    db = runtime.db
    path = Path(marker_path) if marker_path else default_marker(db.path)
    if not str(path):
        return False
    seen = db.get_setting(WATCH_SETTING)
    marker = take_marker(path)
    state = interruption_state(marker, boot_id_path=boot_id_path)
    with db.lock, db.conn:
        db.conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (WATCH_SETTING, "1"))
    if marker is None and not seen:
        # First start after this feature deploys: the old server wrote no
        # marker, and a crash-free history must not read as unplanned.
        return False
    claims = db._exec(
        "SELECT q.name,q.note,a.name AS handle,a.conv_id AS holder_line,c.name AS line_name "
        "FROM line_resource_claims q JOIN attachments a ON a.id=q.attachment_id "
        "JOIN conversations c ON c.id=a.conv_id WHERE q.granted_at IS NOT NULL "
        "ORDER BY a.conv_id,q.id").fetchall()
    bodies = interruption_notice(state, stale_live_rows(db), [dict(row) for row in claims])
    for conv_id, body in bodies.items():
        await post_system_notice(runtime, conv_id, body)
    return bool(bodies)


async def prepare_startup(runtime) -> None:
    """Settle pre-boot state before any reattachment or request can claim a row."""
    if hub := getattr(runtime, "screen_hub", None):
        hub.updates.start()
    try:
        await post_interruption_notices(runtime)
    except Exception:
        logger.exception("startup interruption notice failed; continuing")
    runtime.db.mark_stale_attachments()


async def engage_startup(runtime, *, prepared=False) -> None:
    """Run one-shot housekeeping in a tracked background task after pre-boot state settles."""
    if not prepared:
        await prepare_startup(runtime)
    try:
        await sweeps.run_async(runtime, "startup", lambda: _sweep_storage(runtime.db))
    except sweeps.SweepAlreadyRunning:
        pass  # a manual sweep already owns full-sweep admission
    except Exception:
        logger.exception("worktree sweep failed; continuing")
    try:
        await asyncio.to_thread(reap_legacy_temp, runtime.db)
    except Exception:
        logger.exception("legacy temp reap failed; continuing")
    try:
        await asyncio.to_thread(reap_previous_tmp_root, runtime.db)
    except Exception:
        logger.exception("previous tmp root reap failed; continuing")
    try:
        from .retirement_evidence import pack_stored
        await asyncio.to_thread(pack_stored, runtime.db)
    except Exception:
        logger.exception("retirement evidence packing failed; continuing")
    try:
        from . import scope_sweep
        owned = [getattr(adapter, "memory_scope", None) for adapter in runtime.live.values()]
        await asyncio.to_thread(scope_sweep.sweep_empty_scopes, owned)
    except Exception:
        logger.exception("process scope sweep failed; continuing")


def sweep_orphaned_worktrees(db):
    """Run line and auxiliary storage cleanup under the same admission."""
    return sweeps.run(db, "startup", lambda: _sweep_storage(db))


def _sweep_storage(db):
    from .storage_cleanup import collect

    report = collect(db)
    # Preserve the existing auxiliary startup sweep alongside line storage cleanup.
    from .storage_survey import known_repositories
    from .review_worktrees import sweep_review_worktrees
    from .scratch_worktrees import sweep_scratch_worktrees
    sweeps.phase("auxiliary", report)
    for root in known_repositories(db):
        for sweep in (sweep_review_worktrees, sweep_scratch_worktrees):
            try:
                sweep(db, root, report=report)
            except Exception:
                sweeps.failed("Some auxiliary worktree cleanup failed.")
                logger.exception("auxiliary worktree sweep failed for %s; continuing", root)
    return report
