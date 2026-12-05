"""Which lines a purge is deleting right now, counted so overlapping purges of one line cannot unmark it."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager


@contextmanager
def being_deleted(db, ids):
    """Mark lines as going away for the length of the block; each entry counts, each exit releases one."""
    ids = list(dict.fromkeys(ids))
    counts = db.__dict__.setdefault("deleting_counts", Counter())
    counts.update(ids)
    try:
        yield
    finally:
        counts.subtract(ids)
        for line_id in ids:
            if counts[line_id] <= 0:
                del counts[line_id]


def is_deleting(db, conv_id: str) -> bool:
    """True while a live erase (``retiring_lines``) or any purge is deleting the line."""
    counts = getattr(db, "deleting_counts", {})
    return conv_id in getattr(db, "retiring_lines", ()) or counts.get(conv_id, 0) > 0
