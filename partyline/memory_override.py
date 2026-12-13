"""Apply an explicit human memory change to a live scope."""

import asyncio
import subprocess
import sys

from fastapi import HTTPException

from .memory_live_raise import _raise_sync
from .memory_sampler import read_usage
from .process_counts import counts
from .process_exit import SCOPE
from .process_memory import backstop_bytes, format_memory_bytes, parse_size
from .resource_budget import cap_bytes, reject_if_full, settings


async def apply_override(runtime, att, limit):
    adapter = runtime.live.get(att['id'])
    unit = getattr(adapter, 'memory_scope', None)
    if (not sys.platform.startswith('linux') or not isinstance(unit, str)
            or not SCOPE.fullmatch(unit)):
        raise HTTPException(409, 'stop the attachment before changing its memory limit; '
                                 'live scope unavailable')
    target = parse_size(limit)
    if target < cap_bytes(att, settings(runtime.db)):
        reading = await asyncio.to_thread(read_usage, adapter)
        if reading is None:
            raise HTTPException(409, 'current live memory usage is unavailable; stop the attachment first')
        raw = reading[3]
        if min(target, backstop_bytes(target)) <= raw:
            raise HTTPException(409, f'current raw live usage is {format_memory_bytes(raw)} ({raw} bytes); '
                                     'choose a higher cap or stop the process first')
    if counts(att):
        reject_if_full(runtime.db, target, exclude_id=att['id'])
    try:
        ok = await asyncio.to_thread(_raise_sync, unit, limit)
    except (OSError, subprocess.SubprocessError):
        ok = False
    if not ok:
        raise HTTPException(409, 'live scope update could not be verified; '
                                 'stop the attachment before changing its memory limit')
    adapter.memory_limit = limit
