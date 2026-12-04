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


class Links(dict):
    """File id -> the lines that link it, plus the newest message id the scan had seen."""

    watermark: int = 0


def _scan(store, owner: dict[str, str], start: int, newest: int, found: dict[str, list[str]]) -> None:
    """Add to ``found`` every line other than a file's owner whose messages ``start``..``newest`` link it."""
    while start <= newest:
        for row in store._query(
                "SELECT conv_id, body FROM messages WHERE id>=? AND id<? "
                "AND body LIKE '%/api/media/%'", (start, start + _SCAN_CHUNK)):
            for file_id in _MEDIA_LINK.findall(row["body"] or ""):
                if owner.get(file_id, row["conv_id"]) != row["conv_id"]:
                    lines = found.setdefault(file_id, [])
                    if row["conv_id"] not in lines:
                        lines.append(row["conv_id"])
        start += _SCAN_CHUNK


def _newest(store) -> int:
    return store._query("SELECT max(id) AS n FROM messages")[0]["n"] or 0


def forwarded_elsewhere(store, conv_ids: set[str]) -> Links:
    """File id -> the lines that link it, for files owned by ``conv_ids`` (oldest link first).

    Run once for the whole set, off the event loop. Which of those lines survive is decided when a
    file's owner is erased (:func:`holder`), so a recipient that is skipped or refused still keeps
    the file. A forward comes after the upload it quotes, so the scan starts at the oldest upload and
    reads message ids in chunks, letting other writers in between.
    """
    marks = ",".join("?" * len(conv_ids))
    owned = store._query(f"SELECT id, conv_id, message_id FROM images WHERE conv_id IN ({marks})",
                         tuple(conv_ids))
    found = Links({row["id"]: [] for row in owned})
    found.watermark = _newest(store)
    if owned:
        _scan(store, {row["id"]: row["conv_id"] for row in owned},
              min(row["message_id"] for row in owned), found.watermark, found)
    return found


def refreshed(store, links: dict[str, list[str]] | None, conv_id: str) -> dict[str, list[str]]:
    """``links`` brought up to date for the files ``conv_id`` owns now, just before it is erased.

    Files that reached the line after the batch scan are scanned in full; for every other file only
    the messages newer than the scan are read, so a forward committed since is not missed.
    """
    owned = store._query("SELECT id, message_id FROM images WHERE conv_id=?", (conv_id,))
    seen = links.watermark if isinstance(links, Links) else 0
    fresh = Links({key: list(value) for key, value in (links or {}).items()})
    fresh.watermark = _newest(store)
    new = [row for row in owned if row["id"] not in fresh]
    for row in new:
        fresh[row["id"]] = []
    if new:
        _scan(store, {row["id"]: conv_id for row in new}, min(row["message_id"] for row in new),
              fresh.watermark, fresh)
    fresh_ids = {row["id"] for row in new}
    known = {row["id"]: conv_id for row in owned if row["id"] not in fresh_ids}
    if known:
        _scan(store, known, seen + 1, fresh.watermark, fresh)
    return fresh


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
