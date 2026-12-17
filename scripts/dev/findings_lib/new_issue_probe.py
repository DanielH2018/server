"""The `findings` source for cc-wait: whether the register gained a free issue since a baseline.

`cc-wait findings [--repo OWNER/NAME] [--after N | --milestone "<title>"]` runs this through
`.claude/wait-sources/findings`. It answers the question an orchestrator with an empty queue
asks, "has anything new been filed that I could pick up?", without re-running
`findings.py next` in a loop.

    findings.py new-issues --describe              # terminal states, as JSON
    findings.py new-issues [--repo R] [--after N] [--milestone none]  # the state now, one JSON line
    findings.py new-issues [--repo R] --milestone "<title>"           # one project and the pool

THE STATE.

    none                (open)  no free issue past the baseline
    new                 0       one or more; the detail is JSON naming each one
    gh-unauthenticated  4       gh exited 4: no login is configured, which no wait fixes
    unknown-milestone   64      `--milestone` names a title no milestone has

cc-wait refuses a source whose terminal states all exit 0, since it could never report a
failure, so these two failures end the wait.

"Free" is `claim.free_issues`, the definition `next` prints, so the wait ends exactly when
`next` would list an issue past the baseline. A new issue that is claimed, deferred,
blocked, held for the operator or named by an open PR keeps the wait open.

THE NUMBER BASELINE. With no `--milestone`, or `--milestone none`, the wait ends on a free
issue numbered above the baseline. `--milestone none` counts only the issues no open
milestone holds, through `milestone.held_issues`, the filter `next --milestone` applies.
`--after N` is the baseline, and survives a resume unchanged. With no `--after`, the baseline
is the highest open issue number when the wait starts. Every `none` detail names the
baseline so a resume can pass it as `--after`.

THE PROJECT BASELINE. `--milestone "<title>"` is a sub-coordinator's wait. It watches the
milestone and the pool, the issues no open milestone holds, because a sub-coordinator refills
from both. Its baseline is two sets, each recorded when the wait starts. The project set is
the milestone's free issues, and the wait ends on a free project issue outside it: one filed
above every number, an older one that `milestone add` files in the project, or one whose
claim was released, deferral date passed or blocker closed. The pool set is every pool issue
the wait has read, free or not, and the wait ends on a free pool issue that is not
`solo_only` and that the set lacks: one filed after the wait began, or one a closed milestone
returned to the pool. An older pool issue that frees up in place does not end it, because
re-reading every unfree pool issue each tick costs one call per issue. Each row of the `new`
detail carries `from`, `project` or `pool`. A number cannot express
that, so `--after` with a title is refused with exit 64.

WHERE A BASELINE IS KEPT. cc-wait keeps no state between reads, so a file under
`$XDG_CACHE_HOME/findings-wait/`, keyed on the register, the working directory and the
milestone, holds a baseline the wait recorded itself; the first read that reaches GitHub
with no file records it. A number wait's `--describe`, which cc-wait runs once per wait,
deletes the file, so a resumed number wait with no `--after` re-baselines, and an issue
filed between the two runs is missed. A project wait keeps its file across a resume, and
deletes it when it reports `new`, so the next wait starts from the project as it is then.

ANY OTHER FAILED READ EXITS 1, through `findings.main`'s gh-failure handler, and prints
nothing on stdout, so cc-wait retries it. It is never read as "nothing new".

ONE REST REQUEST A QUIET READ. The open issues come from one `gh api` call: the 100 newest.
A project wait makes two, one for the 100 newest the project holds and one for the pool,
which it takes from the 100 newest open issues; an older pool issue that frees up is outside
its view. An issue past the baseline costs one more call for open PR bodies, plus one per
thread it carries (comments, open blockers). A project wait's first read threads every issue
the project holds and every unheld pool issue, and each later read threads every such issue
outside its baseline, claimed ones included. The interval is 300s; see
`gh_calls.REST_TIMEOUT` for why REST.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import date
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path


from dev.findings_lib.boundaries import FindingsTools
from dev.findings_lib.cli import Subcommand, add_milestone
from dev.findings_lib.claim import free_issues
from dev.findings_lib.gh_calls import (
    newest_open_issues,
    rest_issue,
    rest_open_pr_refs,
    threaded_issues,
)
from dev.findings_lib.issue_model import PR_REPO, Issue, today_utc
from dev.findings_lib.milestone import (
    NO_MILESTONE,
    UnknownMilestone,
    held_issues,
    titled,
)
from lib.exit_codes import FINDINGS_BAD_ARGS
from lib.wait_reading import Reading


class State(StrEnum):
    NONE = "none"
    NEW = "new"
    GH_UNAUTHENTICATED = "gh-unauthenticated"
    UNKNOWN_MILESTONE = "unknown-milestone"


# gh's documented exit code for "authentication required".
GH_AUTH_REQUIRED = 4

TERMINAL: dict[State, int] = {
    State.NEW: 0,
    State.GH_UNAUTHENTICATED: 4,
    State.UNKNOWN_MILESTONE: FINDINGS_BAD_ARGS,
}

# The fields an orchestrator groups and launches on without another read.
REPORTED = (
    "number",
    "title",
    "severity",
    "paths",
    "no_vetted_remediation",
    "solo_only",
)


def baseline_file(repo: str | None, cwd: Path, milestone: str | None) -> Path:
    """Where a wait with no `--after` keeps its baseline.

    Keyed on ``repo``'s register, ``cwd`` and ``milestone``, so two waits a session runs
    on different milestones do not share one.
    """
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    waited = f"{repo or PR_REPO}\0{cwd}\0{milestone or ''}"
    key = hashlib.sha256(waited.encode()).hexdigest()[:16]
    return cache / "findings-wait" / f"{key}.json"


def describe(baseline: Path | None) -> dict:
    """cc-wait's description, after forgetting any baseline a previous wait left at ``baseline``."""
    if baseline is not None:
        baseline.unlink(missing_ok=True)
    # DECIDED: not `remote`. cc-wait would serve another wait's cached `none` on this wait's
    # first tick, so the baseline would be recorded up to 270s late, and an issue filed in
    # that gap would sit under it. One REST call per 300s is cheap enough to never share.
    return {"terminal": TERMINAL, "interval_s": 300}


def _recorded(baseline: Path, key: str) -> object:
    try:
        return json.loads(baseline.read_text())[key]
    except OSError, ValueError, KeyError, TypeError:
        return None


def _recorded_set(baseline: Path, side: str) -> frozenset[int] | None:
    recorded = _recorded(baseline, side)
    if not isinstance(recorded, list):
        return None
    try:
        return frozenset(int(n) for n in recorded)
    except TypeError, ValueError:
        return None


def _record(baseline: Path, recorded: Mapping[str, object]) -> None:
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text(json.dumps(recorded))


def _free_rows(
    issues: list[Issue], tools: FindingsTools, today: date, milestone: str | None
) -> list[dict]:
    if not issues:
        return []
    pr_refs = rest_open_pr_refs(tools)
    return free_issues(
        issues, tools, pr_refs=pr_refs, today=today, milestone=milestone
    )[0]


def _new(rows: list[dict], **baseline: object) -> Reading[State]:
    issues = [{k: r[k] for k in (*REPORTED, "from") if k in r} for r in rows]
    return Reading(State.NEW, json.dumps({**baseline, "issues": issues}))


def read(
    tools: FindingsTools,
    after: int | None,
    baseline: Path,
    today: date,
    milestone: str | None = None,
) -> Reading[State]:
    """The state of a wait on a number baseline, as cc-wait's state and detail.

    Args:
        tools: the boundaries every gh call goes through, aimed at the register.
        after: the `--after` baseline, or None to use the one recorded at ``baseline``.
        baseline: the file a wait with no `--after` records its baseline in.
        today: the date a Not Before date is compared to.
        milestone: None, or `NO_MILESTONE` to count only the issues no open milestone holds.

    Raises:
        subprocess.SubprocessError, OSError: a gh read failed; there is no verdict.
        KeyError: an issue or a blocker came back without its `state`; no verdict either.
    """
    raw = {int(str(data["number"])): data for data in newest_open_issues(tools)}
    if after is None:
        recorded = _recorded(baseline, "after")
        after = recorded if isinstance(recorded, int) else None
    if after is None:
        after = max(raw, default=0)
        _record(baseline, {"after": after})
    # Cut before threading: each kept issue costs a read for its comments and blockers.
    kept = held_issues(
        [rest_issue(data) for n, data in raw.items() if n > after],
        milestone,
        tools.owner_name,
        gh_json=tools.gh_json,
    )
    newer = threaded_issues([raw[i.number] for i in kept], tools)
    rows = _free_rows(newer, tools, today, milestone)
    if not rows:
        held = f"; {len(newer)} newer withheld" if newer else ""
        return Reading(State.NONE, f"no new free issue above #{after}{held}")
    return _new(rows, after=after)


def read_project(
    tools: FindingsTools, title: str, baseline: Path, today: date
) -> Reading[State]:
    """The state of a wait on the milestone titled ``title`` and on the pool, as cc-wait's state and detail.

    A sub-coordinator refills from its project first and from the pool second, so the wait
    watches both. The pool is the issues no open milestone holds, less the `solo_only` ones,
    which no fan-out batch may take. The first read records at ``baseline`` the project's
    free issues and every pool issue it read, and reports `none`. Each later read reports
    `new` for a free issue outside its side's set, each row tagged `from` `project` or
    `pool`, and deletes ``baseline`` so the next wait records its own. A pool issue read and
    not free joins the set, so it ends nothing later. A side the file does not record is
    recorded on this read and ends nothing.

    Raises:
        subprocess.SubprocessError, OSError: a gh read failed; there is no verdict.
        KeyError: an issue or a blocker came back without its `state`; no verdict either.
        UnknownMilestone: no milestone has the title ``title``.
    """
    number = titled(title, tools.owner_name, gh_json=tools.gh_json)["number"]
    project_raw = newest_open_issues(tools, milestone=number)
    pool_raw = {int(str(d["number"])): d for d in newest_open_issues(tools)}
    unheld = held_issues(
        [rest_issue(d) for d in pool_raw.values()],
        NO_MILESTONE,
        tools.owner_name,
        gh_json=tools.gh_json,
    )
    known = {side: _recorded_set(baseline, side) for side in ("free", "pool")}
    in_project = {int(str(d["number"])) for d in project_raw}
    # Cut before threading: each kept issue costs a read for its comments and blockers.
    sides = {
        "free": [
            d for d in project_raw if int(str(d["number"])) not in (known["free"] or ())
        ],
        "pool": [
            pool_raw[i.number]
            for i in unheld
            if i.number not in (known["pool"] or ()) and i.number not in in_project
        ],
    }
    newer = threaded_issues([*sides["free"], *sides["pool"]], tools)
    pool_numbers = {int(str(d["number"])) for d in sides["pool"]}
    rows = [
        {**r, "from": "pool" if r["number"] in pool_numbers else "project"}
        for r in _free_rows(newer, tools, today, title)
    ]
    rows = [r for r in rows if r["from"] == "project" or not r["solo_only"]]
    found = {
        "free": [r for r in rows if r["from"] == "project"],
        "pool": [r for r in rows if r["from"] == "pool"],
    }
    fresh = [r for side in known if known[side] is not None for r in found[side]]
    if fresh:
        baseline.unlink(missing_ok=True)
        return _new(fresh)
    # The pool side keeps every issue it has threaded, free or not, so a claimed or solo-only
    # pool issue costs one read per wait rather than one per tick.
    recorded = {
        "free": sorted(known["free"] or {r["number"] for r in found["free"]}),
        "pool": sorted({*(known["pool"] or ()), *pool_numbers}),
    }
    if known["free"] is None or set(recorded["pool"]) != known["pool"]:
        _record(baseline, recorded)
    if None in known.values():
        note = (
            f"; {len(found['free'])} free in the project and {len(found['pool'])} in the "
            "pool at the start"
        )
    else:
        withheld = len(newer) - len(pool_numbers)
        note = f"; {withheld} outside the baseline withheld" if withheld else ""
    return Reading(State.NONE, f"no new free issue in `{title}` or the pool{note}")


def cmd_new_issues(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``new-issues`` subcommand: one cc-wait reading, or the description."""
    project = args.milestone not in (None, NO_MILESTONE)
    if project and args.after is not None:
        print(
            'new-issues: --after is a number baseline, and a --milestone "<title>" wait '
            "records the project's free issues instead; drop --after",
            file=sys.stderr,
        )
        return FINDINGS_BAD_ARGS
    baseline = baseline_file(tools.repo, Path.cwd(), args.milestone)
    if args.describe:
        # DECIDED: a project wait keeps its baseline across cc-wait's exit-75 resume, so an
        # issue added in the gap still ends it. A wait killed before `new` leaves its set, and
        # the next wait on that title may end at once on an issue the coordinator saw.
        kept = args.after is not None or project
        print(json.dumps(describe(None if kept else baseline)))
        return 0
    try:
        if project:
            reading = read_project(tools, args.milestone, baseline, today_utc())
        else:
            reading = read(tools, args.after, baseline, today_utc(), args.milestone)
    except UnknownMilestone as exc:
        reading = Reading(State.UNKNOWN_MILESTONE, str(exc))
    except subprocess.CalledProcessError as exc:
        if exc.returncode != GH_AUTH_REQUIRED:
            raise
        detail = (exc.stderr or "").strip().splitlines()[-1:] or ["gh is not logged in"]
        reading = Reading(State.GH_UNAUTHENTICATED, detail[0])
    print(reading.to_json())
    return 0


def _new_issues_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--describe", action="store_true", help="print cc-wait's description"
    )
    parser.add_argument(
        "--after",
        type=int,
        metavar="N",
        help="end on a free issue numbered above N; the highest open number when the "
        'wait starts by default. Refused with --milestone "<title>", whose baseline is '
        "the project's free issues",
    )
    add_milestone(parser)


NEW_ISSUES = Subcommand(
    name="new-issues",
    help="the `findings` source for cc-wait: a free issue past a baseline",
    run=cmd_new_issues,
    arguments=_new_issues_arguments,
)
