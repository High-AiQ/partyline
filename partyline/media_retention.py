"""Uploads that outlive the line that made them because another line still links them.

A forwarded message keeps the original ``/api/media/<id>/...`` URL. Erasing the source line
must not break it, so the file passes, bytes and ownership together, to the line that links it.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

_MEDIA_LINK = re.compile(r"/api/media/([\w-]+)")
_SCAN_CHUNK = 50_000
_VARIANTS = ("path", "thumb_path", "slim_path", "readable_path")


def forwarded_elsewhere(store, conv_ids: set[str]) -> dict[str, list[str]]:
    """File id -> the lines that link it, for files owned by ``conv_ids`` (oldest link first).

    Run once for the whole set, off the event loop. Which of those lines survive is decided when a
    file's owner is erased (:func:`holder`), so a recipient that is skipped or refused still keeps
    the file. A forward comes after the upload it quotes, so the scan starts at the oldest upload and
    reads message ids in chunks, letting other writers in between.
    """
    marks = ",".join("?" * len(conv_ids))
    owned = store._query(f"SELECT id, conv_id, message_id FROM images WHERE conv_id IN ({marks})",
                         tuple(conv_ids))
    found: dict[str, list[str]] = {row["id"]: [] for row in owned}
    if not owned:
        return found
    owner = {row["id"]: row["conv_id"] for row in owned}
    start = min(row["message_id"] for row in owned)
    newest = store._query("SELECT max(id) AS n FROM messages")[0]["n"] or 0
    while start <= newest:
        for row in store._query(
                "SELECT conv_id, body FROM messages WHERE id>=? AND id<? "
                "AND body LIKE '%/api/media/%'", (start, start + _SCAN_CHUNK)):
            for file_id in _MEDIA_LINK.findall(row["body"] or ""):
                if owner.get(file_id, row["conv_id"]) != row["conv_id"]:
                    lines = found[file_id]
                    if row["conv_id"] not in lines:
                        lines.append(row["conv_id"])
        start += _SCAN_CHUNK
    return found


def holder(store, links: list[str], erasing: str) -> str | None:
    """The first linking line that still exists and is not the one being erased."""
    for line_id in links:
        if line_id != erasing and store._query("SELECT 1 FROM conversations WHERE id=?", (line_id,)):
            return line_id
    return None


def _stage(source: Path, target: Path) -> bool:
    """Put a second name or copy of ``source`` at ``target``; True when this call made it."""
    if target.exists():
        return False
    try:
        os.link(source, target)
    except OSError:
        scratch = target.with_name(target.name + ".part")
        shutil.copy2(source, scratch)
        os.replace(scratch, target)
    return True


def hand_over(store, file_id: str, new_owner: str) -> None:
    """Give every variant of one file to ``new_owner``, keeping the old paths valid until the switch.

    New names are staged first and the database switches to them in one commit; the old names go
    only afterwards. A failure while staging removes what was staged and leaves the file as it was.
    """
    row = store._query(f"SELECT {', '.join(_VARIANTS)} FROM images WHERE id=?", (file_id,))[0]
    directory = store._conv_dir(new_owner)
    directory.mkdir(parents=True, exist_ok=True)
    root = store.root.resolve()
    moved: dict[str, str | None] = {}
    old: list[Path] = []
    made: list[Path] = []
    try:
        for column in _VARIANTS:
            relative = row[column]
            moved[column] = None
            if not relative:
                continue
            name = Path(relative).name
            source = (store.root / relative).resolve()
            if source.is_file() and source.is_relative_to(root):
                if _stage(source, directory / name):
                    made.append(directory / name)
                old.append(source)
            moved[column] = f"{new_owner}/{name}"
    except OSError:
        for path in made:
            path.unlink(missing_ok=True)
        raise
    with store.db.lock:
        store.db.conn.execute(
            "UPDATE images SET conv_id=?, path=?, thumb_path=?, slim_path=?, readable_path=? WHERE id=?",
            (new_owner, *(moved[column] for column in _VARIANTS), file_id))
        store.db.conn.commit()
    for path in old:
        if path.parent != directory.resolve():
            path.unlink(missing_ok=True)
