"""The textfile gauge of fan-out work that waits on a person, written by each ruling pass.

WHY. Most of the fan-out pipeline's idle hours are work that waits on a person, and nothing
counted them as they happened. Over 2026-10-13 to 10-18, 15 PRs idled more than 2h before
their first land attempt, 207h in all. Every one was opened between 21:00 and 05:00 UTC, and
the lander held four of them about 10h each for touching its own surface.

WHERE IT RUNS. `fanout.py land-server` already reads daniel-server's review records and the
agent user's, over one ssh call each, and the open PRs in one `gh` call, and `autoland.problems` already says why each PR
is held. A timer of its own would repeat both reads against the `ufw limit ssh` budget. So
the pass writes the gauge after it has judged every PR, from what it already read, plus one
local read: daniel-box's own review records.

WHAT COUNTS. Only a reason that a person must clear:

- `lander-surface`: the lander's own paths, or a file list at the listing cap.
- `operator-step`: any reason `operator_hold.hold` gives: the reviewer's request for an
  operator ruling, an unchecked operator box, hold wording in the PR body, or a body that
  could not be read.
- `findings-remain`: findings left after the fix round, which hold the batch.
- `needs-input`: the batch ended `needs-input`, as one whose review did not complete does.

An eligible PR waits on the session that coordinates the batch and is not counted. So does a PR
held for any other `pr_hold.Reason`: a head that moved since the review, a CI gate that did not
pass, and a record that ended `pr` with no completed review. A PR-based wait ends when its PR
closes or merges, so a record counts only while its PR is open. Its age runs from the record's save time, which is when
the batch handed the PR over. On daniel-box, the operator's batch lands its own PR whatever it
touches, so its record counts only as `needs-input` or `findings-remain`.

DECIDED: issues held for the operator (`operator-assist`, `operator-only`) are not counted.
They are parked for the operator by design, so their oldest age would always be the largest and
would hide every other reason.

Each pass also stamps every counted PR wait into `operator-waits.json` beside the lander's
logs: `{"pr", "reason", "since"}` when a pass first sees the PR held for that reason,
and `until` when a later pass sees it held for another reason or not at all. The gauge gives
the age of the oldest open wait; the stamps say which PR's wait ended when, and
`scripts/dev/pipeline_timeline.py` joins them into `waited_h`. A stamp has the pass's resolution (10 minutes).

A pass that could not read one of those records or GitHub writes nothing. The file then ages, and
node-exporter's `node_textfile_mtime_seconds` shows that, where a write of zeros would
report the unread waits as cleared.
"""

import json
import os
import subprocess
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path


from dev.fanout_lib.pr_hold import Hold, Reason
from dev.fanout_lib.record_store import saved_at

TEXTFILE = Path("/var/lib/node-exporter-textfile/fanout_operator_waits.prom")
# The reasons a person must clear, and the gauge's labels.
REASONS = (
    Reason.LANDER_SURFACE,
    Reason.OPERATOR_STEP,
    Reason.FINDINGS_REMAIN,
    Reason.NEEDS_INPUT,
)
_BOX_REASONS = frozenset({Reason.FINDINGS_REMAIN, Reason.NEEDS_INPUT})
STAMPS_FILE = "operator-waits.json"
# A closed stamp is kept this long; the timeline reads a window of days, never months.
STAMP_KEEP_S = 60 * 86400


def counted_reason(host: str, hold: Hold) -> Reason | None:
    """The reason the gauge counts `hold` under for `host` ("server" or "box"), else None.

    Only a reason in `REASONS` counts. "box" is a record of the operator's on daniel-box, whose
    batch lands its own PR whatever it touches, so only the reasons in `_BOX_REASONS` hold it.
    """
    counted = _BOX_REASONS if host == "box" else REASONS
    return hold.reason if hold.reason in counted else None


def waits(
    judged: Iterable[tuple[Hold, Mapping]],
    box: Iterable[tuple[Hold, Mapping]],
) -> dict[Reason, list[float]]:
    """Each reason's wait start times.

    Args:
        judged: (hold, record) for each PR `autoland.run` ruled on.
        box: (hold, record) for each PR of the operator's daniel-box batches still open.
    """
    out: dict[Reason, list[float]] = {r: [] for r in REASONS}
    for host, pairs in (("server", judged), ("box", box)):
        for hold, rec in pairs:
            reason = counted_reason(host, hold)
            if reason is None:
                continue
            start = saved_at(str(rec.get("file") or ""))
            if start is not None:
                out[reason].append(start.timestamp())
    return out


def restamp(
    entries: Iterable[Mapping], held: Mapping[int, str], now: float
) -> list[dict]:
    """The stamp list after one pass: close a wait that ended, open one that began.

    Args:
        entries: the stamps read from the file; one without a number `pr` and `since` is dropped.
        held: PR number to the reason it is held for in this pass; a PR not in it waits on nobody.
        now: the pass's epoch second.
    """
    out: list[dict] = []
    open_now: set[tuple[int, str]] = set()
    for entry in entries:
        pr, reason, since = entry.get("pr"), entry.get("reason"), entry.get("since")
        if not isinstance(pr, int) or not isinstance(since, (int, float)):
            continue
        until = entry.get("until")
        if until is None and held.get(pr) == reason:
            open_now.add((pr, str(reason)))
        elif until is None:
            entry = {**entry, "until": round(now)}
        elif not isinstance(until, (int, float)) or now - until > STAMP_KEEP_S:
            continue
        out.append(dict(entry))
    out.extend(
        {"pr": pr, "reason": reason, "since": round(now)}
        for pr, reason in sorted(held.items())
        if (pr, reason) not in open_now
    )
    return out


def read_stamps(path: Path) -> list[dict]:
    """The stamps in `path`, or [] when it is absent, torn or not a list."""
    try:
        data = json.loads(path.read_text())
    except OSError, ValueError:
        return []
    return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []


def record_stamps(path: Path, held: Mapping[int, str], now: float) -> None:
    """Rewrite the stamp file for this pass; raises OSError when it cannot be written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    stamps = restamp(read_stamps(path), held, now)
    write(path, json.dumps(stamps, sort_keys=True) + "\n")


def render(starts: Mapping[Reason, list[float]], now: float) -> str:
    """The textfile body: an oldest age for every reason, 0 included."""
    lines = [
        "# HELP homelab_awaiting_operator_oldest_seconds Age of the oldest fan-out wait on a "
        "person, by reason; 0 when none.",
        "# TYPE homelab_awaiting_operator_oldest_seconds gauge",
    ]
    for r in REASONS:
        oldest = min(starts.get(r) or [now])
        lines.append(
            f'homelab_awaiting_operator_oldest_seconds{{reason="{r}"}} {max(0, int(now - oldest))}'
        )
    return "\n".join(lines) + "\n"


def write(path: Path, body: str) -> bool:
    """Write `body` to `path` atomically, readable by node-exporter; False when the directory is gone.

    mktemp in the directory, chmod 0644, then rename, because a bare temporary file is 0600
    and the exporter's user could not read it.
    """
    if not path.parent.is_dir():
        return False
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(body)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True


def read_local_records(reader: str) -> list[dict]:
    """daniel-box's own recent review records, read by the same script daniel-server runs."""
    done = subprocess.run(
        ["python3", "-I", "-"],
        input=reader,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    try:
        data = json.loads(done.stdout) if done.returncode == 0 else []
    except ValueError:
        return []
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []
