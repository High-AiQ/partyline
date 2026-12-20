"""Bounded cleanup on update events; retain the running and rollback binaries, never follow links."""
import contextlib
import shutil
from pathlib import Path

from .config import config_path
from .update_release import parse


def installer(path):
    if path is None:
        return
    root = config_path().parent / "updates"
    path = Path(path)
    if (root.is_symlink() or path.parent.is_symlink() or path.parent == root
            or not path.parent.resolve().is_relative_to(root.resolve())):
        return
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)
        path.parent.rmdir()


def versions(previous, current):
    if len(previous) != 1:
        return  # Python/source launchers have no installer-owned versions directory.
    old = Path(previous[0]).parent
    root = old.parent
    if root.name != "versions" or not parse(old.name) or not parse(current):
        return
    with contextlib.suppress(OSError):
        for folder in root.iterdir():
            if (folder.name not in (old.name, current) and parse(folder.name)
                    and parse(folder.name) < parse(current) and folder.is_dir() and not folder.is_symlink()):
                with contextlib.suppress(OSError):
                    shutil.rmtree(folder)
