"""The dotfiles repo's Mac test on main: did it fail, and has a landing gone too long without it?

A dotfiles change lands without its Mac test when GitHub has no Mac to run it on, so main can
hold changes no Mac has tested. The dotfiles repo's `mac-retry.yml` asks for the test again every
hour, and nothing there reports the answer, or that the retries stopped. This does.

It walks main's CI runs from the newest back to the last one whose Mac test passed. main is
linear, so that pass covers every older landing, and the landings after it are what a failure
or a long wait is about. The answers come through `Sources.get_json_cached`, so a cycle in which
nothing changed spends no GitHub quota.
"""

import time
from datetime import datetime
from typing import NamedTuple

from bridge.config import Config
from bridge.sources import Sources
from bridge.streaks import down_streak
from bridge.types import CheckResult, JsonObject, as_list, as_object, as_object_list

API = "https://api.github.com/repos/DanielH2018/dotfiles/actions"
RUNS_URL = (
    API
    + "/workflows/ci.yml/runs?branch=main&event=push&exclude_pull_requests=true&per_page=20"
)
JOBS_URL = API + "/runs/%d/jobs?per_page=100"


class Landing(NamedTuple):
    """One CI run on main, and what its Mac test said: None when no Mac has run it."""

    name: str
    pushed: float
    passed: bool | None


def _mac_passed(jobs: list[JsonObject]) -> bool | None:
    """The macOS job's verdict, or None when it was cancelled before any runner took it."""
    macs = [
        job
        for job in jobs
        if any(
            str(label).startswith("macos-")
            for label in as_list(job["labels"], "labels")
        )
    ]
    if len(macs) != 1:
        raise RuntimeError("a CI run has %d macOS jobs, expected 1" % len(macs))
    if macs[0]["conclusion"] == "cancelled" and not macs[0]["steps"]:
        return None
    return macs[0]["conclusion"] == "success"


def read_landings(cfg: Config, src: Sources) -> list[Landing]:
    """main's landings, newest first, down to the last one whose Mac test passed."""
    headers = {
        "Authorization": "Bearer " + cfg.DEPLOY_PIPELINE_GITHUB_TOKEN,
        "Accept": "application/vnd.github+json",
    }
    body = as_object(src.get_json_cached(RUNS_URL, headers), "runs")
    landings: list[Landing] = []
    for run in as_object_list(body.get("workflow_runs"), "workflow_runs"):
        passed = None
        if run["status"] == "completed":
            jobs = as_object(src.get_json_cached(JOBS_URL % run["id"], headers), "jobs")
            passed = _mac_passed(as_object_list(jobs.get("jobs"), "jobs"))
        landings.append(
            Landing(
                name="%s %s" % (str(run["head_sha"])[:8], run["display_title"]),
                pushed=datetime.fromisoformat(str(run["created_at"])).timestamp(),
                passed=passed,
            )
        )
        if passed:
            break
    if not landings:
        raise RuntimeError("main has no CI runs")
    return landings


def mac_verdict(landings: list[Landing], now: float, max_wait_s: float) -> CheckResult:
    """The verdict on `landings`, as `read_landings` orders them. Pure."""
    since = [landing for landing in landings if not landing.passed]
    names = [landing.name for landing in since]
    failed = [landing.name for landing in since if landing.passed is False]
    if failed:
        return CheckResult(
            False,
            "the dotfiles Mac test failed on main at %s; landed since it last passed: %s"
            % (failed[0], "; ".join(names)),
            names,
        )
    if since and now - since[-1].pushed > max_wait_s:
        return CheckResult(
            False,
            "the dotfiles Mac test has not run on main for %.0fh; untested: %s"
            % ((now - since[-1].pushed) / 3600, "; ".join(names)),
            names,
        )
    return CheckResult(
        True, "dotfiles main: %d landing(s) wait for a Mac test" % len(since)
    )


def check_dotfiles_mac_test(
    cfg: Config, src: Sources, now: float | None = None
) -> tuple[bool, str]:
    """Down when the Mac test failed on main, or a landing has waited too long for it."""
    if not cfg.DEPLOY_PIPELINE_GITHUB_TOKEN:
        return True, "dotfiles Mac test check disabled (no GitHub token)"
    streaks = src.state.down_streaks
    try:
        landings = read_landings(cfg, src)
    except Exception as e:
        streaks["dotfiles_mac_test"], ok, msg = down_streak(
            streaks.get("dotfiles_mac_test", 0),
            cfg.DOTFILES_CI_UNREADABLE_CONSECUTIVE,
            "cannot read the dotfiles CI runs: %s" % e,
            "waiting out a GitHub API fault",
        )
        return CheckResult(ok, msg, ["CI runs unreadable"])
    streaks["dotfiles_mac_test"] = 0
    now = time.time() if now is None else now
    return mac_verdict(landings, now, cfg.DOTFILES_MAC_TEST_MAX_WAIT_S)
