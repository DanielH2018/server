"""Where the review pipeline saves one record per finished batch, and how a batch's are read."""

import json
import re
from collections.abc import Iterator
from pathlib import Path

STATE_DIR = Path.home() / ".local" / "state" / "fanout-review"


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
