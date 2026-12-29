"""Where the review pipeline saves one record per batch run, and how a batch's are read."""

import json
import re
from collections.abc import Iterator
from pathlib import Path

STATE_SUBDIR = Path(".local") / "state" / "fanout-review"
STATE_DIR = Path.home() / STATE_SUBDIR


def held_hook_root(state_dir: Path, batch: str) -> Path:
    """Where `batch`'s copy of the hooks sits, outside its worktree."""
    return state_dir / f"{batch}-stop-hook"


def saved_records(state_dir: Path, batch: str) -> Iterator[tuple[str, dict]]:
    """The file name and content of each readable record of `batch`, newest first."""
    saved = re.compile(rf"{re.escape(batch)}-\d{{8}}T\d{{6}}Z\.json")
    if not state_dir.is_dir():
        return
    for path in sorted(state_dir.iterdir(), reverse=True):
        if not saved.fullmatch(path.name):
            continue
        try:
            record = json.loads(path.read_text())
        except OSError, ValueError:
            continue
        if isinstance(record, dict):
            yield path.name, record
