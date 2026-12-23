"""The textfile gauge of fan-out work that waits on a person, written by each lander pass.

WHY. Most of the fan-out pipeline's idle hours are work that waits on a person, and nothing
counted them as they happened. Over 2026-10-13 to 10-18, 15 PRs idled more than 2h before
their first land attempt, 207h in all. Every one was opened between 21:00 and 05:00 UTC, and
the lander held four of them about 10h each for touching its own surface.

WHERE IT RUNS. `fanout.py land-server` already reads daniel-server's review records over one
ssh call and the open PRs in one `gh` call, and `autoland.problems` already says why each PR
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

A transient reason, such as a draft, waits on the pipeline and is not counted. A reason in
`COORDINATOR_REASONS` waits on the session that coordinates the batch, because the lander
judges the same review record on every pass: a head that moved since the review, a CI gate
that did not pass, a record that ended `pr` with no completed review, and a batch that ran as an agent user,
whose PR only a `land.sh` run as that user on daniel-box hands to the agent's lander. `reason_of` names those too, so
`place status` reads them as `needs-input`, and the gauge leaves them out. A PR-based wait ends when its PR closes or merges, so a record
counts only while its PR is open. Its age runs from the record's save time, which is when
the batch handed the PR over. On daniel-box, a batch lands its own PR whatever it touches,
so a daniel-box record counts only as `needs-input` or `findings-remain`.

DECIDED: issues held for the operator (`operator-assist`, `operator-only`) are not counted.
They are parked for the operator by design, so their oldest age would always be the largest and
would hide every other reason.

Each pass also stamps every counted PR wait into `operator-waits.json` beside the lander's
logs: `{"pr", "reason", "since"}` when a pass first sees the PR held for that reason,
and `until` when a later pass sees it held for another reason or not at all. The gauge says
how many waits are open; the stamps say which PR's wait ended when, and
`scripts/dev/pipeline_timeline.py` joins them into `waited_h`. A stamp has the pass's resolution (10 minutes).

A pass that could not read daniel-server or GitHub writes nothing. The file then ages, and
node-exporter's `node_textfile_mtime_seconds` shows that, where a write of zeros would
report the server's waits as cleared.
"""

import json
import os
import re
import subprocess
import tempfile
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from pathlib import Path


from dev.fanout_lib import operator_hold
from dev.findings_lib.issue_model import OPERATOR_ASSIST, OPERATOR_ONLY, Issue

TEXTFILE = Path("/var/lib/node-exporter-textfile/fanout_operator_waits.prom")
REASONS = (
    "lander-surface",
    "operator-step",
    "findings-remain",
    "needs-input",
)
# Rulings the lander repeats until the batch's coordinator acts. Not gauge labels.
COORDINATOR_REASONS = ("head-moved", "ci-gate", "review-incomplete", "agent-lands")
_PROBLEM_REASONS = (
    (
        re.compile(r"^it changes the lander's own surface|at the listing cap$"),
        "lander-surface",
    ),
    (
        re.compile("^(?:" + "|".join(map(re.escape, operator_hold.PREFIXES)) + ")"),
        "operator-step",
    ),
    (re.compile(r"^\d+ findings remain after the fix round$"), "findings-remain"),
    (re.compile(r"^the batch ended 'needs-input'"), "needs-input"),
    (re.compile(r"^the head moved since the review "), "head-moved"),
    (re.compile(r"^the CI gate did not pass "), "ci-gate"),
    (re.compile(r"^the review did not complete "), "review-incomplete"),
    (re.compile(r"^the batch ran as the '[^']+' agent user"), "agent-lands"),
)
_BOX_REASONS = frozenset({"findings-remain", "needs-input"})
_STAMP = re.compile(r"-(\d{8}T\d{6}Z)\.json$")
STAMPS_FILE = "operator-waits.json"
# A closed stamp is kept this long; the timeline reads a window of days, never months.
STAMP_KEEP_S = 60 * 86400


def reason_of(problem: str) -> str:
    """The waiting reason a `problems` text names, or "" for a ruling the lander clears itself.

    One of `REASONS`, which wait on a person, or of `COORDINATOR_REASONS`.
    """
    for pattern, reason in _PROBLEM_REASONS:
        if pattern.search(problem):
            return reason
    return ""


def counted_reason(host: str, problem: str) -> str:
    """The reason the gauge counts `problem` under for `host` ("server" or "box"), else "".

    Only a reason in `REASONS` counts. On daniel-box a batch lands its own PR whatever it
    touches, so only the reasons in `_BOX_REASONS` hold it.
    """
    reason = reason_of(problem)
    if reason not in REASONS or (host == "box" and reason not in _BOX_REASONS):
        return ""
    return reason


def saved_at(rec: Mapping) -> float | None:
    """The epoch second a review record was saved, from the stamp in its file name."""
    found = _STAMP.search(str(rec.get("file") or ""))
    if not found:
        return None

    return (
        datetime.strptime(found.group(1), "%Y%m%dT%H%M%SZ")
        .replace(tzinfo=UTC)
        .timestamp()
    )


def waits(
    judged: Iterable[tuple[str, Mapping]],
    box: Iterable[tuple[str, Mapping]],
) -> dict[str, list[float]]:
    """Each reason's wait start times.

    Args:
        judged: (problem text, record) for each daniel-server PR still open.
        box: (problem text, record) for each daniel-box PR still open.
    """
    out: dict[str, list[float]] = {r: [] for r in REASONS}
    for host, pairs in (("server", judged), ("box", box)):
        for problem, rec in pairs:
            reason = counted_reason(host, problem)
            if not reason:
                continue
            start = saved_at(rec)
            if start is not None:
                out[reason].append(start)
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


def render(starts: Mapping[str, list[float]], now: float) -> str:
    """The textfile body: a count and an oldest age for every reason, 0 included."""
    lines = [
        "# HELP homelab_awaiting_operator Fan-out work that waits on a person, by reason.",
        "# TYPE homelab_awaiting_operator gauge",
    ]
    lines += [
        f'homelab_awaiting_operator{{reason="{r}"}} {len(starts.get(r, []))}'
        for r in REASONS
    ]
    lines += [
        "# HELP homelab_awaiting_operator_oldest_seconds Age of the oldest such wait; 0 when none.",
        "# TYPE homelab_awaiting_operator_oldest_seconds gauge",
    ]
    for r in REASONS:
        oldest = min(starts.get(r) or [now])
        lines.append(
            f'homelab_awaiting_operator_oldest_seconds{{reason="{r}"}} {max(0, int(now - oldest))}'
        )
    return "\n".join(lines) + "\n"


ISSUE_STATES = (
    "free",
    "claimed",
    "deferred",
    "blocked",
    OPERATOR_ASSIST,
    OPERATOR_ONLY,
)


def issue_states(issues: Iterable[Issue], today: str) -> dict[str, int]:
    """How many open `claude` issues sit in each state, read from labels, blockers and claims.

    An operator hold wins, then a Not Before date later than `today` (`deferred`), then an
    open "blocked by" issue (`blocked`), then a held `Claim:` comment (`claimed`); the rest
    are `free`. This is an
    approximation of `findings.py next`, which needs ssh to each batch's host to judge a
    claim and a PR read to withhold an issue an open PR closes. A stale claim counts as `claimed` here, so the count can read low, and an
    issue an open PR closes counts as `free`, so it can read high. On 2026-10-18 it read 54
    against `next`'s 56; the idle rule asks only whether the count is above 0.
    """
    out: dict[str, int] = dict.fromkeys(ISSUE_STATES, 0)
    for issue in issues:
        if issue.hold:
            out[issue.hold] += 1
        elif issue.deferred_on(date.fromisoformat(today)):
            out["deferred"] += 1
        elif issue.open_blockers:
            out["blocked"] += 1
        elif issue.holder:
            out["claimed"] += 1
        else:
            out["free"] += 1
    return out


def render_queue(states: Mapping[str, int], capacity: Mapping[str, int]) -> str:
    """The issue-queue and batch-capacity gauge families.

    The live batch count is not written here: `claude_fanout_batch_pids_current`, from
    `claude-cgroup-metrics.sh`, already has one series per running batch on each host.
    """
    lines = [
        "# HELP findings_issues Open claude-labelled issues by state, from their labels and blockers.",
        "# TYPE findings_issues gauge",
        *(f'findings_issues{{state="{s}"}} {states.get(s, 0)}' for s in ISSUE_STATES),
        "# HELP fanout_batch_capacity The live fan-out batches a host admits.",
        "# TYPE fanout_batch_capacity gauge",
        *(
            f'fanout_batch_capacity{{host="{h}"}} {n}'
            for h, n in sorted(capacity.items())
        ),
    ]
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
