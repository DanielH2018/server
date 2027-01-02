"""Where the review pipeline saves one record per batch run, and how they are read back."""

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

STATE_SUBDIR = Path(".local") / "state" / "fanout-review"
STATE_DIR = Path.home() / STATE_SUBDIR
SAVED_FORMAT = "%Y%m%dT%H%M%SZ"
# `<batch>-<saved>.json`, as `batch_run.BatchRun.save` names a record. A batch id leads with
# its first issue's number.
_RECORD_NAME = re.compile(r"(?P<batch>(?P<issue>\d+)\S*)-(?P<saved>\d{8}T\d{6}Z)\.json")


class Saved(NamedTuple):
    """One review record, with what its file name says.

    Attributes:
        batch: the batch id.
        issue: the batch's first issue.
        at: when the pipeline saved the record.
        record: the record, as `review_record.Record` wrote it.
    """

    batch: str
    issue: int
    at: datetime
    record: dict


def saved_at(name: str) -> datetime | None:
    """When the record named `name` was saved, or None for a name no record has."""
    found = _RECORD_NAME.fullmatch(name)
    return _stamp(found["saved"]) if found else None


def _stamp(text: str) -> datetime:
    return datetime.strptime(text, SAVED_FORMAT).replace(tzinfo=UTC)


def held_hook_root(state_dir: Path, batch: str) -> Path:
    """Where `batch`'s copy of the hooks sits, outside its worktree."""
    return state_dir / f"{batch}-stop-hook"


def records(
    state_dir: Path, since: datetime | None = None, batch: str | None = None
) -> Iterator[Saved]:
    """Each readable record under `state_dir`, a batch's records oldest first.

    Args:
        state_dir: the directory the pipeline saves to; an absent one holds no record.
        since: leave out a record saved before this.
        batch: only this batch's records.
    """
    for path in sorted(state_dir.glob("*.json")):
        name = _RECORD_NAME.fullmatch(path.name)
        if not name or (batch is not None and name["batch"] != batch):
            continue
        at = _stamp(name["saved"])
        if since is not None and at < since:
            continue
        try:
            record = json.loads(path.read_text())
        except OSError, ValueError:
            continue
        if isinstance(record, dict):
            yield Saved(name["batch"], int(name["issue"]), at, record)
