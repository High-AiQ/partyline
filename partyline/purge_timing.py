"""Name every purge step that is slow, so the next slow host says which one."""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager

logger = logging.getLogger(__name__)

SLOW_MS = 500
clock = time.perf_counter  # tests replace this; nothing here sleeps


@contextmanager
def purge_step(name: str, line_id: str = ""):
    """Log ``purge step <name> took N ms line=<id>`` when the step is slow."""
    started = clock()
    try:
        yield
    finally:
        elapsed = int((clock() - started) * 1000)
        if elapsed > SLOW_MS:
            logger.warning("purge step %s took %d ms line=%s", name, elapsed, line_id or "-")
