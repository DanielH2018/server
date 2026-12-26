#!/usr/bin/env python3
"""Judge Renovate from its Dependency Dashboard issue and write two host-check verdicts.

homelab-renovate-dashboard.timer runs this as the deploy user every hour on daniel-box. One read of
Renovate's own open issues gives both verdicts:

  renovate-running  is down when the dashboard is missing, or nothing has updated it for STALE_DAYS.
                    Renovate rewrites it on every run, so a stopped Renovate opens no PR and reads
                    as an empty backlog everywhere else.
  renovate-lookups  is down when the dashboard has named the same dependency as a failed lookup for
                    LOOKUP_HOLD_S, or when it no longer has the section every dashboard ends with. A
                    dependency Renovate cannot look up gets no PR and raises no other signal. Most
                    failures are a registry's bad hour and clear on Renovate's next run.

`<state dir>/lookups.json` holds the time each failing dependency was first seen. A read that fails
writes no verdict, leaves that file alone and exits 0, so the checks page only after
`--deadline-s` seconds without a good read.
The script changes nothing on GitHub.

Usage: renovate_dashboard.py [-h] [--repo OWNER/NAME] [--state-dir DIR] [--textfile-dir DIR]
                             --deadline-s SECONDS
"""

import argparse
import http.client
import json
import re
import subprocess
import sys
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

sys.path.append("/usr/lib/homelab")
from github_rest import (
    JsonValue,
    as_object_list,
    as_str,
    github_get,
    github_token,
    text_or,
)
from host_lib import atomic_write, log, recheck_if_down, write_check_textfile
from renovate_identity import BOT_LOGIN

RUNNING = "renovate-running"
LOOKUPS = "renovate-lookups"

TITLE = "Dependency Dashboard"
STALE_DAYS = 8
LOOKUP_HOLD_S = 48 * 3600
# Renovate renders this section on every dashboard, so a body without it is not one this parses.
INVENTORY_HEADER = "## Detected Dependencies"
# One failure, in the warning callout or in the Repository Problems list.
_FAILED = re.compile(r"Failed to look up ([^`\n]+)")
_UNNAMED_MARKERS = (
    "failed to look up the following dependencies",
    "package lookup failures",
)
UNNAMED = "a dependency the dashboard does not name"


@dataclass(frozen=True)
class Dashboard:
    """The Dependency Dashboard issue: when it last changed, and its markdown."""

    updated: datetime
    body: str


@dataclass(frozen=True)
class Verdict:
    """One check's result and the line that explains it."""

    ok: bool
    why: str


def find_dashboard(issues: JsonValue) -> Dashboard | None:
    """The dashboard among Renovate's open issues, which also list its PRs, or None.

    Raises:
        ValueError: `issues` is not an array of objects, or the dashboard carries no timestamp.
    """
    for issue in as_object_list(issues, "renovate issues"):
        if issue.get("title") == TITLE and "pull_request" not in issue:
            updated = as_str(issue.get("updated_at"), "dashboard updated_at")
            return Dashboard(
                datetime.fromisoformat(updated), text_or(issue.get("body"))
            )
    return None


def failed_lookups(body: str) -> set[str]:
    """Each dependency the dashboard says Renovate could not look up, without the reason."""
    named = {match.split(": ")[0].strip() for match in _FAILED.findall(body)}
    if not named and any(marker in body.lower() for marker in _UNNAMED_MARKERS):
        return {UNNAMED}
    return named


def judge_running(dashboard: Dashboard | None, now: float) -> Verdict:
    """Whether Renovate has rewritten its dashboard within STALE_DAYS."""
    if dashboard is None:
        return Verdict(False, f"no open issue titled {TITLE!r} by {BOT_LOGIN}")
    days = (now - dashboard.updated.timestamp()) / 86400
    return Verdict(days <= STALE_DAYS, f"dashboard last updated {days:.1f} days ago")


def judge_lookups(
    dashboard: Dashboard | None, first_seen: dict[str, float], now: float
) -> tuple[Verdict, dict[str, float]]:
    """Whether a lookup has failed for LOOKUP_HOLD_S, and the first-seen times to keep.

    With no dashboard this check stays up and keeps its times, because renovate-running reports it.
    """
    if dashboard is None:
        return Verdict(True, "not judged: there is no dashboard"), first_seen
    if INVENTORY_HEADER not in dashboard.body:
        return Verdict(False, f"dashboard has no {INVENTORY_HEADER!r}"), first_seen
    seen = {name: first_seen.get(name, now) for name in failed_lookups(dashboard.body)}
    held = sorted(name for name, since in seen.items() if now - since >= LOOKUP_HOLD_S)
    if held:
        return Verdict(False, "cannot look up: " + ", ".join(held)), seen
    return Verdict(True, f"{len(seen)} lookup failure(s), none held 48 hours"), seen


def read_first_seen(path: Path) -> dict[str, float]:
    """The first-seen times, or none when the file is missing or damaged."""
    try:
        data = json.loads(path.read_text())
    except OSError, ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {name: float(at) for name, at in data.items() if type(at) in (int, float)}


def fetch_issues(repo: str) -> JsonValue:
    """Renovate's open issues and PRs, oldest first: the dashboard is older than any open PR."""
    return github_get(
        f"repos/{repo}/issues?state=open&creator={urllib.parse.quote(BOT_LOGIN)}"
        "&sort=created&direction=asc&per_page=100",
        github_token({}, subprocess.run),
        user_agent="renovate-dashboard",
    )


def main(
    argv: list[str],
    fetch: Callable[[str], JsonValue] = fetch_issues,
    now: float | None = None,
) -> int:
    """Read the dashboard once and write both verdicts. Returns 0 whatever they are."""
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").split("\n\n")[0], allow_abbrev=False
    )
    parser.add_argument("--repo", default="DanielH2018/server")
    parser.add_argument(
        "--state-dir", type=Path, default=Path("/var/lib/homelab-renovate-dashboard")
    )
    parser.add_argument(
        "--textfile-dir", type=Path, default=Path("/var/lib/node-exporter-textfile")
    )
    parser.add_argument("--deadline-s", type=int, required=True)
    args = parser.parse_args(argv)
    started = time.time()
    now = started if now is None else now
    state = args.state_dir / "lookups.json"

    def read() -> tuple[Verdict, Verdict, dict[str, float]]:
        dashboard = find_dashboard(fetch(args.repo))
        lookups, first_seen = judge_lookups(dashboard, read_first_seen(state), now)
        return judge_running(dashboard, now), lookups, first_seen

    try:
        running, lookups, first_seen = recheck_if_down(
            read, lambda reading: reading[0].ok and reading[1].ok
        )
    except (OSError, ValueError, http.client.HTTPException) as exc:
        log(f"no verdict: could not read the dashboard: {exc}")
        return 0
    atomic_write(str(state), json.dumps(first_seen, sort_keys=True))
    for check, verdict in ((RUNNING, running), (LOOKUPS, lookups)):
        log(f"check={check} status={'up' if verdict.ok else 'down'} {verdict.why}")
        write_check_textfile(
            args.textfile_dir / f"{check}.prom",
            check,
            success=verdict.ok,
            deadline_s=args.deadline_s,
            started=started,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
