"""The downloads directory: where slskd puts a finished file, and which old ones to delete.

Lidarr imports a download as a hardlink, so a file with one link never became a library file:
Lidarr refused its folder, or took only some of the folder's tracks.

Tests: uv run pytest k8s/roles/slskd/tests/test_downloads_dir.py
"""

import os
import stat
import time
from collections.abc import Callable
from pathlib import Path

# Soularr moves refused folders into this one, so it stays when it empties.
KEPT_DIRS = ("failed_imports",)
UNLINKED_DAYS = float(os.environ.get("UNLINKED_DAYS", "30"))


def local_path(downloads_dir: Path, remote: str) -> Path:
    """Where slskd puts a finished download: <downloads>/<remote folder>/<file name>."""
    parts = remote.replace("\\", "/").split("/")
    if len(parts) > 1:
        return downloads_dir / parts[-2] / parts[-1]
    return downloads_dir / parts[-1]


def sweep(root: Path, dry_run: bool, log: Callable[[str], None]) -> None:
    """Runs `prune` at `UNLINKED_DAYS` and logs what it did, or why it could not."""
    try:
        for note in prune(root, UNLINKED_DAYS * 86400, time.time(), dry_run):
            log(note)
    except OSError as e:
        log("track-fetch: could not clean up downloads: %s" % e)


def prune(root: Path, max_age_s: float, now: float, dry_run: bool) -> list[str]:
    """Deletes each file under `root` that has one link and has not changed for `max_age_s`.

    Age is the inode's change time, not the file's modification time: moving a folder into
    `failed_imports`, or deleting the library's link to a file, starts the wait again.

    Args:
        root: the downloads directory. Nothing outside it is touched.
        max_age_s: how long a file is left after its last change.
        now: the current time, in seconds since the epoch.
        dry_run: name what would go and delete nothing.

    Returns:
        One line for the log per file, then a count line; empty when nothing is old enough.
    """
    notes, freed, emptied = [], 0, set()
    for base, _, names in os.walk(root):
        for name in names:
            path = Path(base) / name
            try:
                found = path.lstat()
                if not stat.S_ISREG(found.st_mode) or found.st_nlink != 1:
                    continue
                if now - found.st_ctime <= max_age_s:
                    continue
                if not dry_run:
                    path.unlink()
                    emptied.add(path.parent)
            except FileNotFoundError:
                # slskd or Soularr moved it while the walk ran.
                continue
            freed += found.st_size
            verb = "WOULD delete" if dry_run else "deleted"
            notes.append("%s unlinked download %s" % (verb, path.relative_to(root)))
    for folder in sorted(emptied, key=lambda p: len(p.parts), reverse=True):
        _remove_empty(folder, root)
    if notes:
        notes.append("unlinked downloads: %d files, %d MiB" % (len(notes), freed >> 20))
    return notes


def _remove_empty(folder: Path, root: Path) -> None:
    """Removes `folder` and then each parent the removal empties, stopping at `root`."""
    while folder != root and not (folder.parent == root and folder.name in KEPT_DIRS):
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent
