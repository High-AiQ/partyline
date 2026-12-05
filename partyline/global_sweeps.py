"""Machine-wide cleanups a purge triggers, run once after the request in the background.

A purge needs only its own line's files gone before it answers. The walks over
shared locations (the legacy temp folders, expired telemetry) do not depend on
which line left, so a batch asks for them once and nobody waits on them.
One sweep runs at a time; a request that lands while it runs earns exactly one
more pass, which sees everything that request left behind.
"""

from __future__ import annotations

import asyncio
import logging

from .legacy_tmp import reap_legacy_temp
from .purge_timing import purge_step
from .tool_telemetry import prune

logger = logging.getLogger(__name__)

_state = {"task": None, "again": False}


def sweep(db) -> None:
    with purge_step("reap_legacy_temp"):
        reap_legacy_temp(db)
    with purge_step("prune_tool_telemetry"):
        prune(db)


async def _run(db) -> None:
    try:
        while True:
            _state["again"] = False
            try:
                await asyncio.to_thread(sweep, db)
            except Exception:
                logger.exception("post-purge sweep failed; continuing")
            if not _state["again"]:
                return
    finally:
        _state["task"] = None


def request_sweep(db) -> asyncio.Task | None:
    """Start the sweep, or mark the running one to go round once more. Returns the task."""
    task = _state["task"]
    if task is not None and not task.done():
        _state["again"] = True
        return task
    _state["task"] = asyncio.get_running_loop().create_task(_run(db))
    return _state["task"]


async def settled() -> None:
    """Wait for the sweep in flight, if any (tests; shutdown)."""
    while (task := _state["task"]) is not None and not task.done():
        await task
