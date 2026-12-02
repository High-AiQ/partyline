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

LIVE = ("starting", "running")
STOP_TIMEOUT = 2.5
logger = logging.getLogger(__name__)


def row_still_live(runtime, att_id: str, owner: str | None) -> bool:
    """Whether the row is still this activation's live claim (checked synchronously)."""
    row = runtime.db.get_attachment(att_id)
    return row is not None and row["runtime_owner"] == owner and row["status"] in LIVE


def _gone(adapter) -> bool:
    """Confirmed gone: the adapter says so itself. No ``alive`` means unconfirmed."""
    alive = getattr(adapter, "alive", None)
    return alive is not None and not alive()


async def clear_stale_live(runtime, att: dict, source: str) -> None:
    """Stop and drop a lingering adapter whose row is not live; raise if it will not stop."""
    att_id = att["id"]
    adapter = runtime.live.get(att_id)
    if adapter is None or att["status"] in LIVE:
        return
    pid = getattr(getattr(adapter, "proc", None), "pid", None)
    logger.warning("stale live adapter attachment=%s row=%s pid=%s source=%s",
                   att_id, att["status"], pid, source)
    try:
        from .attachment_stop_audit import direct_stop
        from .orchestrator_revive import ordered_detach
        from .tmp_owners import record

        await asyncio.to_thread(record, att_id, adapter)
        direct_stop(att_id, source)
        with ordered_detach(runtime, att_id):
            await asyncio.wait_for(adapter.stop(), STOP_TIMEOUT)
    except Exception:
        logger.exception("stopping stale adapter %s failed", att_id)
    if not _gone(adapter) and getattr(adapter, "alive", None) is not None:
        where = f" (pid {pid})" if pid else ""
        raise HTTPException(
            409,
            f"@{att['name']} is marked {att['status']} but its process{where} is still running "
            "and would not stop; end that process by hand, then try again",
        )
    if runtime.live.get(att_id) is adapter:
        runtime.live.pop(att_id, None)
    runtime.memory_usage.pop(att_id, None)


async def adapter_for_detach(runtime, att: dict, source: str):
    """The adapter a detach should stop; an exited row's leftover is cleared first."""
    await clear_stale_live(runtime, att, source)
    return runtime.live.get(att["id"])
