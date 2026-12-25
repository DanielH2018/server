#!/usr/bin/env python3
"""Say whether the hourly timer may start an agent run, before the run spends anything.

`homelab-renovate-agent.service` runs this as its `ExecCondition=`, for a start by
`homelab-renovate-agent-ready.timer` alone. A run starts when a Renovate PR became landable since
the last run started and no other has become landable for `READY_QUIET_MIN`.

It asks the lander's own questions (`land_renovate_pr.refusals` and `approval_reasons`), so a
PR that still needs the operator starts nothing. It gives no landing permission: the session
picks the PRs, and the lander checks each one again. A denied role is known here by its branch's
`k8s_autodeploy-false` slug, because this user cannot read the checkout that lists the roles.

It starts nothing while promotion is held, from `REBOOT_LEAD_MIN` before the weekly reboot until its
no-promotion window closes, or after `READY_DAILY_CAP` starts in 24 hours. An answer it cannot read starts nothing either: the
daily timer runs without this check.

Config from /etc/renovate-agent/config.env. Stdlib only.
Exit codes, which systemd reads: 0 starts the run, 1 skips it, 255 fails the unit, which pages.

Usage: ready_gate.py   (takes no arguments; -h/--help prints this text)
"""

import json
import os
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from typing import NamedTuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.append("/usr/lib/homelab")
from agent_toolbox import TOOLS, AgentTools, log, read_file
from branch_rebuild import ci_gate_runs, gh_json
from ci_verdict import (
    CI_GATE_NAME,
    CIVerdict,
    ci_verdict,
    parse_check_runs,
    parse_commit_statuses,
)
from host_lib import atomic_write, install_excepthook, parse_env_file
from land_renovate_pr import (
    APPROVER,
    PR_FIELDS,
    approval_reasons,
    read_api,
    read_both,
    refusals,
)
from prom_envelope import prom_result
from renovate_agent import CONFIG, LAST_START_FILE, open_prs
from renovate_floor import (
    FLOOR_FILE,
    SOAK_CONTEXT,
    Routine,
    read_floor,
    soak_passed,
    soak_problem,
)
from weekly_window import in_weekly_window

RUN, SKIP, CRASH = 0, 1, 255
DAY_S = 86400
# The epoch seconds of this check's own starts, for the cap.
STARTS_FILE = "ready-starts.json"
# Prometheus runs on daniel-box alone, the host this agent runs on.
PROM_URL = "http://127.0.0.1:9090"
BLOCKERS = {
    "homelab_deploy_hold_active": "promotion is held",
    "homelab_deploy_reboot_window_active": "the weekly reboot's window is open",
}
# The no-promotion window opens 5 h 25 min before the reboot. A run with landings can take an hour, and
# one still going when the window opens would wait in it until the reboot kills it.
REBOOT_LEAD_MIN = 480
# How Renovate's PR body says that Renovate merges the PR itself.
AUTOMERGE = "**Automerge**: Enabled"


def verdict(ready: list[float], last_start: float, now: float, quiet_s: float) -> str:
    """Why no run may start; "" when one may.

    `ready` holds when each landable PR became landable, and `last_start` is when any timer last
    started a run.
    """
    fresh = [r for r in ready if r > last_start]
    if not fresh:
        return "no PR became landable since the last run"
    if now - max(fresh) < quiet_s:
        return "a PR became landable inside the quiet period"
    return ""


def blocker(get: Callable[[str], object]) -> str:
    """What stops promotion, by Prometheus; "" when nothing does. `get` answers a URL's JSON."""
    query = urllib.parse.urlencode({"query": f'{{__name__=~"{"|".join(BLOCKERS)}"}}'})
    try:
        found = {
            s["metric"]["__name__"]: float(s["value"][1])
            for s in prom_result(get(f"{PROM_URL}/api/v1/query?{query}"))
        }
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        return f"Prometheus cannot be read: {type(exc).__name__}"
    for name, why in BLOCKERS.items():
        if name not in found:
            return f"Prometheus has no {name}"
        if found[name] != 0:
            return why
    return ""


class Review(NamedTuple):
    """One review of a PR: who left it, its state, the commit it is of, and its ISO 8601 time."""

    login: str
    state: str
    commit: str
    at: str


def parse_reviews(raw: object) -> list[Review]:
    """The `reviews` of a `gh pr view` answer; a field GitHub leaves out reads as ""."""
    return [
        Review(
            (r.get("author") or {}).get("login") or "",
            r.get("state") or "",
            (r.get("commit") or {}).get("oid") or "",
            r.get("submittedAt") or "",
        )
        for r in (raw if isinstance(raw, list) else [])
    ]


def approved_at(reviews: list[Review], head: str) -> str | None:
    """When `APPROVER` approved `head`, or None when their newest review does not approve it."""
    verdicts = ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
    theirs = [r for r in reviews if r.login == APPROVER and r.state in verdicts]
    newest = max(theirs, key=lambda r: r.at, default=None)
    if newest and newest.state == "APPROVED" and newest.commit == head:
        return newest.at
    return None


def landable_since(
    number: int, repo: str, tools: AgentTools, floor: tuple[str, ...]
) -> float | None:
    """When PR `number` became landable without a person, or None while it is not.

    Raises:
        ValueError: GitHub's answer cannot be read.
    """
    fields = f"{PR_FIELDS},title,body,reviews"
    pr = gh_json(tools, "pr", "view", str(number), "--repo", repo, "--json", fields)
    if not isinstance(pr, dict):
        raise ValueError("the answer is not a PR")
    if AUTOMERGE in (pr.get("body") or "") or "(manual" in (pr.get("title") or ""):
        return None
    if refusals(pr, frozenset()):
        return None
    head = pr["headRefOid"]
    runs = ci_gate_runs(head, repo, tools)
    if ci_verdict(parse_check_runs(runs), {CI_GATE_NAME}) is not CIVerdict.PASS:
        return None
    statuses = read_api(tools, f"repos/{repo}/commits/{head}/statuses?per_page=100")
    files = read_api(tools, f"repos/{repo}/pulls/{number}/files?per_page=100")
    ref = f"refs/heads/{pr['headRefName']}"
    events = read_api(tools, f"repos/{repo}/activity?ref={ref}&per_page=100")
    if statuses is None or files is None or events is None:
        raise ValueError("the head's statuses, files or branch activity")
    soak = parse_commit_statuses(statuses)
    if soak_problem(soak):
        return None
    since = [str(r["completed_at"]) for r in runs if r.get("completed_at")]
    since += [s.updated_at.isoformat() for s in soak if s.context == SOAK_CONTEXT][:1]
    routine = Routine(
        read_both(tools, repo, head), datetime.now(UTC), soak_passed(soak)
    )
    if approval_reasons(files, events, head, floor, routine):
        approval = approved_at(parse_reviews(pr.get("reviews")), head)
        if approval is None:
            return None
        since.append(approval)
    return max(datetime.fromisoformat(moment).timestamp() for moment in since)


def get_json(url: str) -> object:
    with urllib.request.urlopen(url, timeout=10) as answer:
        return json.load(answer)


def main(
    tools: AgentTools = TOOLS,
    config_path: str = CONFIG,
    get: Callable[[str], object] = get_json,
    floor_file: str = FLOOR_FILE,
    now: float | None = None,
) -> int:
    cfg = parse_env_file(config_path)
    now = time.time() if now is None else now
    starts_file = os.path.join(cfg["STATE_DIR"], STARTS_FILE)
    starts = [float(s) for s in json.loads(read_file(starts_file) or "[]")]
    last_start = float(
        read_file(os.path.join(cfg["STATE_DIR"], LAST_START_FILE)) or "0"
    )
    cap, quiet_s = int(cfg["READY_DAILY_CAP"]), int(cfg["READY_QUIET_MIN"]) * 60

    def skip(reason: str) -> int:
        log(f"no triggered run: {reason}")
        return SKIP

    if sum(now - s < DAY_S for s in starts) >= cap:
        return skip(f"the cap is {cap} triggered runs in 24 hours")
    reboot = int(cfg["REBOOT_HOUR"]) * 60 + int(cfg["REBOOT_MINUTE"])
    weekday = int(cfg["REBOOT_WEEKDAY"])
    if in_weekly_window(now, weekday, reboot, REBOOT_LEAD_MIN, after_min=0):
        return skip("the weekly reboot is too close")
    blocked = blocker(get)
    if blocked:
        return skip(blocked)
    floor = read_floor(floor_file)
    ready = {}
    try:
        for pr in open_prs(cfg["REPO"], tools):
            since = landable_since(pr.number, cfg["REPO"], tools, floor)
            if since is not None:
                ready[pr.number] = since
    except (RuntimeError, ValueError) as exc:
        return skip(f"GitHub cannot be read: {exc}")
    reason = verdict(list(ready.values()), max([last_start, *starts]), now, quiet_s)
    if reason:
        return skip(reason)
    # Written before the run, so a run that dies early is not started again an hour later.
    atomic_write(starts_file, json.dumps([*starts, now][-cap:]))
    log(f"starting a run; landable: {', '.join(f'#{n}' for n in sorted(ready))}")
    return RUN


if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print((__doc__ or "").strip())
        sys.exit(0)
    install_excepthook()
    try:
        sys.exit(main())
    except Exception as exc:
        sys.excepthook(type(exc), exc, exc.__traceback__)
        sys.exit(CRASH)
