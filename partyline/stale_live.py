"""Heal a process-local adapter that outlived the durable row it served.

``runtime.live`` is memory; the attachment row is the record. When the row
says ``exited``/``detached`` but ``runtime.live`` still holds an adapter, restart
refuses ("already live") and the card offers no detach, so nothing could clear
it. These helpers stop that adapter through its ordinary ``stop()`` and drop the
entry, or tell the person exactly what still runs.
"""

import asyncio
import logging

from fastapi import HTTPException

from .adapters.process_shutdown import process_group_alive

LIVE = ("starting", "running")
STOP_TIMEOUT = 2.5
logger = logging.getLogger(__name__)


def row_still_live(runtime, att_id: str, owner: str | None) -> bool:
    """Whether the row is still this activation's live claim (checked synchronously)."""
    row = runtime.db.get_attachment(att_id)
    return row is not None and row["runtime_owner"] == owner and row["status"] in LIVE


def _group_alive(adapter, pid) -> bool:
    """POSIX only: a native Windows console has no process group to ask."""
    return (pid is not None and getattr(adapter, "_windows", None) is None
            and process_group_alive(pid))


async def clear_stale_live(runtime, att: dict, source: str) -> None:
    """Drop a lingering adapter whose row is not live; raise if its process still runs.

    Only a leader that is still running when stop is about to be sent is ours to stop.
    A leader that already exited is never signalled (its group id may belong to someone
    else now); its own memory scope, named for this activation alone, is released for
    stragglers. After a stop we sent, a surviving leader or group keeps the entry.
    """
    att_id = att["id"]
    adapter = runtime.live.get(att_id)
    if adapter is None or att["status"] in LIVE:
        return
    pid = getattr(getattr(adapter, "proc", None), "pid", None)
    alive = getattr(adapter, "alive", None)
    logger.warning("stale live adapter attachment=%s row=%s pid=%s source=%s",
                   att_id, att["status"], pid, source)
    from .attachment_stop_audit import direct_stop
    from .orchestrator_revive import ordered_detach
    from .tmp_owners import record

    try:
        await asyncio.to_thread(record, att_id, adapter)  # any await first: liveness is read last
    except Exception:
        logger.exception("recording temp ownership of stale adapter %s failed", att_id)
    sent = False

    async def stop_while_leading():
        # Read in the task that signals: nothing yields between this check and stop().
        nonlocal sent
        if alive is not None and not alive():
            return
        sent = True
        adapter._stale_survivors = True  # set before the signal: a cancelled stop is still unconfirmed
        direct_stop(att_id, source)
        await adapter.stop()

    try:
        with ordered_detach(runtime, att_id):
            await asyncio.wait_for(stop_while_leading(), STOP_TIMEOUT)
    except Exception as exc:
        logger.exception("stopping stale adapter %s failed", att_id)
        if alive is None:
            raise HTTPException(409, f"@{att['name']} is marked {att['status']} but its "
                                "leftover process would not stop; restart Partyline to clear it") from exc
    if not sent:
        from .process_exit import release_scope
        await asyncio.to_thread(release_scope, getattr(adapter, "memory_scope", None))
    # An unconfirmed stop stays tracked on the adapter until a retry sees the process gone.
    if getattr(adapter, "_stale_survivors", False):
        if (alive is not None and alive()) or _group_alive(adapter, pid):
            raise HTTPException(
                409,
                f"@{att['name']} is marked {att['status']} but its process"
                f"{f' (pid {pid})' if pid else ''} is still running and would not stop; "
                "end it by hand, then try again",
            )
        adapter._stale_survivors = False
    if runtime.live.get(att_id) is adapter:
        runtime.live.pop(att_id, None)
    runtime.memory_usage.pop(att_id, None)


async def adapter_for_detach(runtime, att: dict, source: str):
    """The adapter a detach should stop; an exited row's leftover is cleared first."""
    await clear_stale_live(runtime, att, source)
    return runtime.live.get(att["id"])
