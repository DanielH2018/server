"""Each host package lists every check its enabled timers write, and its rules agree with the list.

`CheckFailed` and `CheckNotReporting` judge a check by its entry in the list, so an entry that is
lost or wrong is a check nobody watches. The entry comes from the check's `component.yml`, and
`scripts/renderer/tests/host/test_renderer_host_checks.py` tests how its deadline is worked out.

Run: uv run pytest hosts/tests/host_checks/test_expected_checks.py
"""

import os
import re
import subprocess
from datetime import datetime
from functools import cache
from itertools import pairwise

import pytest
from _host_packages import HOSTS, package, shipped_text

from lib import yaml_fast
from lib.host_alerts import selectors
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES
from renderer.renderer_lib.host_checks import CHECK_LIST, producer_text
from validate.validate_lib.host_rules import inventory_hosts, jobs_of

SERIES = re.compile(
    r'homelab_check_expected_deadline_seconds\{check="([^"]+)",severity="(\w+)"'
    r'(?:,own_rule="(\w+)")?\} (\d+)'
)
WRITES = re.compile(
    r"write_listed_check|finish_check|write_check_textfile|homelab_check_deadline_seconds"
)
# Its rule holds 7 minutes so that the unit's own hook pages first.
LEFT_OUT = {"homelab-claude-triage-poll.timer"}
RULES = K8S_ROLES / "observability" / "files" / "rules"
UNITS = "/usr/lib/systemd/system"


# A check lowered to a warning still passes every other test.
CRITICAL_CHECKS = {
    "b2-retention",
    "etcd-restore-drill-vm",
    "etcd-snapshot-offbox",
    "longhorn-backup-health",
    "sd-card-health",
    "ups-secondary-health",
}


def listed(host: str) -> dict[str, tuple[str, str, int]]:
    """Each check `host`'s package lists, with its severity, own rule and deadline."""
    return {
        check: (severity, own_rule, int(seconds))
        for check, severity, own_rule, seconds in SERIES.findall(
            shipped_text(host, CHECK_LIST)
        )
    }


def test_the_critical_checks_are_the_named_ones():
    assert {
        check
        for host in HOSTS
        for check, (severity, *_) in listed(host).items()
        if severity == "critical"
    } == CRITICAL_CHECKS


def alerts_reading(check: str, origin: str) -> set[str]:
    """The alerts whose rule reads the verdict or the last run of `check` on `origin` by name."""
    named = {"homelab_check_success", "homelab_check_last_run_timestamp_seconds"}
    jobs = jobs_of(inventory_hosts())
    found = set()
    for path in RULES.glob("*.yaml"):
        doc: dict = as_object(yaml_fast.safe_load(path.read_text()), path.name)
        for rule in doc["groups"][0]["rules"]:
            if "alert" in rule and any(
                selector.metric in named
                and selector.value("check") == check
                and origin in selector.hosts(jobs)
                for selector in selectors(rule["expr"])
            ):
                found.add(rule["alert"])
    return found


@pytest.mark.parametrize("host", HOSTS)
def test_only_a_checks_own_rule_names_it(host):
    # CheckFailed leaves the verdict to `own_rule`, and the two general rules cover the rest.
    checks = listed(host)
    assert {check: alerts_reading(check, host) for check in checks} == {
        check: {own_rule} if own_rule else set()
        for check, (_, own_rule, _) in checks.items()
    }


@pytest.mark.parametrize("host", HOSTS)
def test_every_enabled_timer_that_writes_a_check_is_listed(host):
    built = package(host)
    writers = {
        timer
        for timer in built.enable_links()
        if timer.endswith(".timer")
        and f"{UNITS}/{timer.removesuffix('.timer')}.service" in built.files
        and WRITES.search(producer_text(built, timer))
    }
    declared = {check.timer for check in built.checks.values()}
    assert declared
    assert declared == writers - LEFT_OUT


_SPAN = re.compile(r"(\d+)(min|h|s)")
_ELAPSE = re.compile(r"(?:Next elapse|Iteration #\d+): \w+ (\S+ \S+) UTC")
_UNIT_S = {"s": 1, "min": 60, "h": 3600}
# Long enough for a monthly timer to cross a 31-day month.
_ITERATIONS = "14"


def _span_s(text: str) -> int:
    found = _SPAN.fullmatch(text)
    assert found, f"teach _SPAN the time span {text!r}"
    return int(found[1]) * _UNIT_S[found[2]]


@cache
def _calendar_gap_s(calendar: str) -> int:
    """The longest gap in seconds between two of `calendar`'s next elapses."""
    out = subprocess.run(
        ["systemd-analyze", "calendar", "--base-time", "2026-01-01 00:00:00 UTC",
         "--iterations", _ITERATIONS, calendar],
        env={**os.environ, "TZ": "UTC", "LC_ALL": "C"},
        capture_output=True, text=True, check=True, timeout=30,
    ).stdout  # fmt: skip
    times = [datetime.fromisoformat(t) for t in _ELAPSE.findall(out)]
    assert len(times) == int(_ITERATIONS), out
    return int(max(b - a for a, b in pairwise(times)).total_seconds())


def longest_gap_s(timer: str) -> int:
    """The longest gap in seconds between two runs the text of a `.timer` unit schedules."""
    settings: dict[str, list[str]] = {}
    for name, value in re.findall(r"^(\w+)=(.+)$", timer, re.M):
        settings.setdefault(name, []).append(value)
    gaps = [_calendar_gap_s(c) for c in settings.get("OnCalendar", [])]
    gaps += [_span_s(s) for s in settings.get("OnUnitActiveSec", [])]
    [gap] = gaps
    return gap + sum(_span_s(s) for s in settings.get("RandomizedDelaySec", []))


@pytest.mark.parametrize("host", HOSTS)
def test_each_deadline_outlasts_the_longest_gap_of_its_timer(host):
    built = package(host)
    gaps = {
        check: longest_gap_s(built.files[f"{UNITS}/{entry.timer}"][0].decode())
        for check, entry in built.checks.items()
    }
    assert gaps
    assert {
        check: (gap, listed(host)[check][2])
        for check, gap in gaps.items()
        if listed(host)[check][2] <= gap
    } == {}
