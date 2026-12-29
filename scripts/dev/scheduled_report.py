#!/usr/bin/env python3
"""Report a scheduled workflow's result on master as one GitHub issue per report.

No deploy gate reads the scheduled runs of the workflows `REPORTS` names (pytest-sweep,
prune-artifacts, renovate-config-canary, host-test-image, stale-branches and
flux-deletion-drill-weekly), so a red one reaches the operator through the issue this tool keeps: it opens the issue on the first red run, comments on it while the workflow
stays red, and closes it on the next green run. At most one such issue per report is open
at a time, found by its exact title in `REPORTS`. pytest-sweep files two reports, one for the
test suite and one for its checks that are not tests, so either closes on its own green.
A red run's comment lists the names its job reported in `--items`: pytest-sweep's failed test
modules, or stale-branches' stale branches.

The `watch` command checks every workflow in `WORKFLOWS` for a schedule that has stopped: a workflow
whose newest scheduled run on master is older than its cron allows gets an issue titled
`Scheduled <workflow> runs have stopped`, which the first run after a fresh one closes. A
workflow GitHub disabled, or whose `schedule:` trigger is gone, never reaches its own report
job, so every report job runs `watch` as a step of its own, after its reports. A workflow with no
scheduled run yet counts from the commit that added its file, so a new workflow gets its cron's
full allowance before the issue opens.

`watch` also opens one issue when the newest test tables stored from master are older than
`suite_tables.MAX_AGE`, and closes it once fresh ones are stored (`lib/suite_tables.py`). A
pytest-sweep whose job stores nothing, or whose schedule stops, is reported that way by any
other workflow's `watch`. Before the first tables are stored, their age counts from the
commit that added `lib/suite_tables.py`.

Every issue it opens carries the `claude` and `workflow-report` labels and a fingerprint
trailer, so `findings.py next` offers it as work. The register admits a github-actions issue
only with that label (`dev/findings_lib/issue_model.py:REGISTER_AUTHOR`'s DECIDED marker), and
reads it as high severity until its Severity field is set. A claimed report that a green run
closes leaves its claim on a closed issue, which every view skips, and the next red run opens
a fresh issue.

Usage:
    python scripts/dev/scheduled_report.py report --report pytest-sweep --repo OWNER/NAME \
        --result failure --run-url URL --items "tests/a/test_x.py tests/b/test_y.py"
    python scripts/dev/scheduled_report.py watch --repo OWNER/NAME

`--report` is a `REPORTS` key, which is the workflow's `name:` for a whole-workflow report.
`--result` is the reported job's result. `failure` is red, and so is `cancelled` for a report
whose `cancel_is_timeout` holds. Any other result but `success` gave no verdict, so the tool
leaves that report's issue unchanged.

Exit codes: 0 every issue is in the state its result calls for; 1 a `gh` call failed.
"""

import sys as _sys


import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from dev.findings_lib.issue_model import WORKFLOW_REPORT_LABEL, fingerprint, trailer
from lib import suite_tables
from lib.cli_help import ArgumentParser
from lib.gh import gh, gh_json
from lib.git import git
from lib.json_types import as_object_list
from lib.repo_paths import REPO


@dataclass(frozen=True)
class Report:
    """One report's issue: its workflow, the exact title it is found by, and what a red run adds.

    `cancel_is_timeout` holds when a cancelled run on master can only have hit its time limit
    or been stopped by hand, so it reports as red. It is false for a workflow whose concurrency
    group lets a run on another ref cancel master's.
    """

    workflow: str
    title: str
    note: str
    cancel_is_timeout: bool


REPORTS = {
    "pytest-sweep": Report(
        workflow="pytest-sweep",
        title="Nightly pytest sweep is red",
        note=(
            "A push to master runs only the modules its diff selects, so nothing else "
            "reports these. `docs/deploy/ci/ci-throughput.md` has what the sweep covers."
        ),
        cancel_is_timeout=True,
    ),
    "pytest-sweep-checks": Report(
        workflow="pytest-sweep",
        title="Nightly sweep's duplicated-block check is red",
        note=(
            "A duplicated block of non-test Python is missing from "
            "`scripts/dev/duplicate_blocks_baseline.txt`. The step summary holds the baseline "
            "the scan would record."
        ),
        cancel_is_timeout=True,
    ),
    "pytest-sweep-tables": Report(
        workflow="pytest-sweep",
        title="Nightly rebuild of the test tables is red",
        note=(
            "CI and landings keep the tables the last green run stored, and after three days a "
            "second issue says they are stale. The step log names what failed. "
            "`docs/deploy/ci/ci-throughput.md` has what the tables are."
        ),
        cancel_is_timeout=True,
    ),
    "prune-artifacts": Report(
        workflow="prune-artifacts",
        title="Scheduled prune-artifacts run is red",
        note=(
            "Old manifest artifact versions and their signatures stay in GHCR until a run "
            "is green. `docs/deploy/flux-deploy-plane.md` has what the prune deletes."
        ),
        cancel_is_timeout=True,
    ),
    "renovate-config-canary": Report(
        workflow="renovate-config-canary",
        title="Daily renovate-config-canary run is red",
        note=(
            "Either the latest Renovate rejects `renovate.json`, or its extract of master "
            "no longer matches `scripts/validate/renovate_expected_deps.tsv`. The step log "
            "names which."
        ),
        cancel_is_timeout=False,  # its group spans refs, so a branch dispatch cancels master's run
    ),
    "host-test-image": Report(
        workflow="host-test-image",
        title="host-test-image publish is red",
        note=(
            "Until a run publishes the image, ci.yml's host_packages and host_tools_arm64 "
            "legs build it from the Dockerfile instead of pulling it."
        ),
        cancel_is_timeout=True,
    ),
    "stale-branches": Report(
        workflow="stale-branches",
        title="Branches on origin are idle with no open PR and no claim",
        note=(
            "Each branch listed has had no commit for a week, and no open PR, findings claim "
            "or Dependency Dashboard entry holds it. Open a PR for it, or delete it with "
            "`git push origin --delete <branch>`. Delete a `renovate/*` branch only once "
            "master has the version it writes. An empty list means the report could not read "
            "the open PRs, the claims, origin's branches or the dashboard; the step log names "
            "which. `scripts/dev/stale_branches.py` has the rules."
        ),
        cancel_is_timeout=True,
    ),
    "flux-deletion-drill-weekly": Report(
        workflow="flux-deletion-drill-weekly",
        title="Weekly Flux deletion drill is red",
        note=(
            "A case of `.github/workflows/flux-deletion-drill.yml` fails on master. Its "
            "`break-glass` and `fresh-cluster` cases rehearse `docs/recovery/break-glass.md`, "
            "so read the failed step's `case=` line before relying on that runbook."
        ),
        cancel_is_timeout=True,
    ),
}

WORKFLOWS = frozenset(r.workflow for r in REPORTS.values())

STALE_TABLES_TITLE = "The nightly test tables are older than three days"

# GitHub has started this repository's scheduled runs up to 10 hours after their cron time.
START_DELAY = timedelta(days=1)

_CRON = re.compile(r"""^\s*-\s*cron:\s*["']([^"']+)["']""", re.MULTILINE)


def open_issue(repo: str, title: str, read: Callable = gh_json) -> int | None:
    """The number of the open issue titled exactly `title` in `repo`, or None."""
    found = read(
        "issue", "list", "--repo", repo, "--state", "open",
        "--search", f'in:title "{title}"', "--json", "number,title",
    )  # fmt: skip
    issues = as_object_list(found, "gh issue list")
    numbers = [
        n
        for i in issues
        if i.get("title") == title and isinstance(n := i.get("number"), int)
    ]
    return min(numbers) if numbers else None


def create_issue(repo: str, title: str, body: str, run: Callable = gh) -> None:
    """Open a register issue titled `title`: labelled, with the fingerprint trailer `next` reads."""
    run(
        "issue", "create", "--repo", repo, "--title", title,
        "--label", "claude", "--label", WORKFLOW_REPORT_LABEL,
        "--body", body + trailer(fingerprint(title, None), "scheduled-report"),
    )  # fmt: skip


def red_body(name: str, run_url: str, items: list[str], *, cancelled: bool) -> str:
    """What a red run writes: the run, each name its job reported, and the note."""
    if cancelled:
        head = f"`{name}` was cancelled on master before it finished, usually at its time limit"
    else:
        head = f"`{name}` failed on master"
    named = "\n".join(f"- `{m}`" for m in items) or (
        "The run names nothing, so read its log for the step that failed."
    )
    return f"{head}: {run_url}\n\n{named}\n\n{REPORTS[name].note}"


def report(
    repo: str,
    name: str,
    result: str,
    run_url: str,
    items: list[str],
    *,
    run: Callable = gh,
    read: Callable = gh_json,
) -> str:
    """Bring report `name`'s issue in `repo` to the state `result` calls for; return what was done."""
    spec = REPORTS[name]
    cancelled = result == "cancelled" and spec.cancel_is_timeout
    if result not in ("success", "failure") and not cancelled:
        return f"{name} result {result}: no verdict, so the issue is unchanged"
    number = open_issue(repo, spec.title, read)
    if result == "success":
        if number is None:
            return f"{name} green, no issue open"
        run(
            "issue", "close", str(number), "--repo", repo,
            "--comment", f"`{name}` is green again: {run_url}",
        )  # fmt: skip
        return f"{name} green, closed #{number}"
    body = red_body(name, run_url, [] if cancelled else items, cancelled=cancelled)
    if number is None:
        create_issue(repo, spec.title, body, run)
        return f"{name} red, opened an issue"
    run("issue", "comment", str(number), "--repo", repo, "--body", body)
    return f"{name} red, commented on #{number}"


def cron_period(expr: str) -> timedelta:
    """The longest gap between two firings of the cron `expr`, for the forms the workflows use.

    Raises:
        ValueError: `expr` restricts the day of the month or the month, or is not five fields.
    """
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError(f"cron {expr!r} is not five fields")
    _minute, hour, day_of_month, month, day_of_week = fields
    if day_of_month != "*" or month != "*":
        raise ValueError(f"cron {expr!r} restricts the day of the month or the month")
    if day_of_week != "*":
        return timedelta(days=7)
    if hour != "*":
        return timedelta(days=1)
    return timedelta(hours=1)


def allowance(workflow_text: str) -> timedelta | None:
    """How old a workflow's newest scheduled run may be, or None when it has no schedule."""
    periods = [cron_period(c) for c in _CRON.findall(workflow_text)]
    return min(periods) + START_DELAY if periods else None


def newest_scheduled_run(
    repo: str, workflow: str, read: Callable = gh_json
) -> datetime | None:
    """When `workflow`'s newest scheduled run on master was created, or None for no run."""
    found = read(
        "run", "list", "--repo", repo, "--workflow", f"{workflow}.yml",
        "--event", "schedule", "--branch", "master", "--limit", "1", "--json", "createdAt",
    )  # fmt: skip
    stamps = [
        datetime.fromisoformat(s)
        for r in as_object_list(found, "gh run list")
        if isinstance(s := r.get("createdAt"), str)
    ]
    return max(stamps) if stamps else None


def added_at(path: str, root: Path = REPO) -> datetime | None:
    """When the commit that added the file at `path` was made, or None when git has no such commit.

    A shallow clone holds no history to read, so it gives None, which reads as long ago.
    """
    if git("rev-parse", "--is-shallow-repository", cwd=root).stdout.strip() == "true":
        return None
    stamp = git(
        "log", "--diff-filter=A", "--format=%cI", "-1",
        "--", path, cwd=root,
    ).stdout.strip()  # fmt: skip
    return datetime.fromisoformat(stamp) if stamp else None


def has_stopped(
    limit: timedelta | None,
    newest: datetime | None,
    added: datetime | None,
    now: datetime,
) -> bool:
    """Whether a schedule has gone longer than `limit` without a run.

    A workflow with no scheduled run yet is measured from `added`, when its file reached
    master, so its first cron firing gets the whole allowance. With no `limit` the
    schedule is missing, which is stopped at once.
    """
    if limit is None:
        return True
    last = newest or added
    return last is None or now - last > limit


def watch_schedules(
    repo: str,
    now: datetime,
    *,
    run: Callable = gh,
    read: Callable = gh_json,
    root: Path = REPO,
) -> list[str]:
    """Open an issue for each workflow in `WORKFLOWS` whose schedule has stopped; close it once fresh."""
    done = []
    for workflow in sorted(WORKFLOWS):
        limit = allowance(
            (root / ".github" / "workflows" / f"{workflow}.yml").read_text()
        )
        newest = newest_scheduled_run(repo, workflow, read)
        added = (
            added_at(f".github/workflows/{workflow}.yml", root)
            if newest is None
            else None
        )
        title = f"Scheduled {workflow} runs have stopped"
        number = open_issue(repo, title, read)
        if not has_stopped(limit, newest, added, now):
            if number is not None and newest is not None:
                run(
                    "issue", "close", str(number), "--repo", repo,
                    "--comment", f"`{workflow}` ran on schedule at {newest.isoformat()}.",
                )  # fmt: skip
                done.append(f"{workflow} schedule running again, closed #{number}")
            continue
        if number is not None:
            continue
        since = newest.isoformat() if newest else "never"
        if newest is None and added is not None:
            since = f"{added.isoformat()} (when its workflow file was added)"
        allowed = (
            f"allows a gap of {limit}"
            if limit
            else "is missing: no `schedule:` trigger"
        )
        body = (
            f"`{workflow}` has had no scheduled run on master since {since}, and its cron "
            f"{allowed}. GitHub disables a workflow's schedule after 60 days without "
            f"repository activity; `gh workflow view {workflow}.yml` shows its state, and "
            f"`gh workflow enable {workflow}.yml` turns it back on."
        )
        create_issue(repo, title, body, run)
        done.append(f"{workflow} schedule stopped, opened an issue")
    return done


def watch_tables(
    repo: str,
    now: datetime,
    *,
    run: Callable = gh,
    read: Callable = gh_json,
    root: Path = REPO,
) -> list[str]:
    """Open an issue when the stored test tables are older than allowed; close it once fresh."""
    stored = suite_tables.newest(repo, read=read)
    fetcher = Path(suite_tables.__file__).relative_to(REPO).as_posix()
    since = stored.created_at if stored else added_at(fetcher, root)
    stale = since is None or now - since > suite_tables.MAX_AGE
    number = open_issue(repo, STALE_TABLES_TITLE, read)
    if stale and number is None:
        held = (
            f"were stored at {stored.created_at.isoformat()}"
            if stored
            else "have never been stored"
        )
        body = (
            f"The test tables {held}. CI's pytest legs select from them, so "
            "a module that changed since runs on every pull request and a new "
            "dependency is missed. The `tables` job of `pytest-sweep.yml` stores them; "
            "`gh workflow run pytest-sweep.yml` starts it."
        )
        create_issue(repo, STALE_TABLES_TITLE, body, run)
        return ["test tables stale, opened an issue"]
    if stored and not stale and number is not None:
        run(
            "issue", "close", str(number), "--repo", repo,
            "--comment", f"Test tables were stored at {stored.created_at.isoformat()}.",
        )  # fmt: skip
        return [f"test tables fresh again, closed #{number}"]
    return []


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser(
        "report", help="bring one report's issue to its result's state"
    )
    one.add_argument("--report", required=True, choices=sorted(REPORTS))
    one.add_argument("--repo", required=True)
    one.add_argument("--result", required=True)
    one.add_argument("--run-url", required=True)
    one.add_argument(
        "--items",
        default="",
        help="space-separated names the run reported, such as test modules",
    )
    watch = sub.add_parser(
        "watch", help="open or close each stopped-schedule and stale-tables issue"
    )
    watch.add_argument("--repo", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "report":
            done = [
                report(
                    args.repo,
                    args.report,
                    args.result,
                    args.run_url,
                    args.items.split(),
                )
            ]
        else:
            now = datetime.now(UTC)
            done = watch_schedules(args.repo, now) + watch_tables(args.repo, now)
            done.insert(0, f"{len(WORKFLOWS)} scheduled workflows watched")
        print("\n".join(done))
    except subprocess.CalledProcessError as exc:
        print(f"gh failed: {(exc.stderr or '').strip()[:300]}", file=_sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
