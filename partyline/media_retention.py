"""Uploads that outlive the line that made them because another line still links them.

A forwarded message keeps the original ``/api/media/<id>/...`` URL. Erasing the source line
must not break it, so the file passes, bytes and ownership together, to the line that links it.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_MEDIA_LINK = re.compile(r"/api/media/([\w-]+)")
_SCAN_CHUNK = 50_000
_VARIANTS = ("path", "thumb_path", "slim_path", "readable_path")


def forwarded_elsewhere(store, conv_ids: set[str]) -> dict[str, str]:
    """File id -> the surviving line that links it, for files owned by ``conv_ids``.

    Run once for the whole set being erased, off the event loop. A forward comes after the
    upload it quotes, so the scan starts at the oldest upload and reads message ids in chunks,
    letting other writers in between.
    """
    marks = ",".join("?" * len(conv_ids))
    owned = store._query(f"SELECT id, message_id FROM images WHERE conv_id IN ({marks})",
                         tuple(conv_ids))
    found: dict[str, str] = {}
    if not owned:
        return found
    ids = {row["id"] for row in owned}
    start = min(row["message_id"] for row in owned)
    newest = store._query("SELECT max(id) AS n FROM messages")[0]["n"] or 0
    while start <= newest and len(found) < len(ids):
        for row in store._query(
                "SELECT conv_id, body FROM messages WHERE id>=? AND id<? "
                "AND body LIKE '%/api/media/%'", (start, start + _SCAN_CHUNK)):
            if row["conv_id"] in conv_ids:
                continue
            for file_id in _MEDIA_LINK.findall(row["body"] or ""):
                if file_id in ids:
                    found.setdefault(file_id, row["conv_id"])
        start += _SCAN_CHUNK
    return found


def hand_over(store, file_id: str, holder: str) -> None:
    """Move every variant of one file into the holder's folder and make the holder its owner."""
    row = store._query(f"SELECT {', '.join(_VARIANTS)} FROM images WHERE id=?", (file_id,))[0]
    directory = store._conv_dir(holder)
    directory.mkdir(parents=True, exist_ok=True)
    root = store.root.resolve()
    moved: dict[str, str | None] = {}
    for column in _VARIANTS:
        relative = row[column]
        moved[column] = None
        if relative:
            name = Path(relative).name
            source = (store.root / relative).resolve()
            if source.is_file() and source.is_relative_to(root):
                os.replace(source, directory / name)
            moved[column] = f"{holder}/{name}"
    with store.db.lock:
        store.db.conn.execute(
            "UPDATE images SET conv_id=?, path=?, thumb_path=?, slim_path=?, readable_path=? WHERE id=?",
            (holder, *(moved[column] for column in _VARIANTS), file_id))
        store.db.conn.commit()
