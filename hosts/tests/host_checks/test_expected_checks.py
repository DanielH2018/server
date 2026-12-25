"""Each host package lists every check its enabled timers write, and `LISTED` is what it should say.

`CheckFailed` and `CheckNotReporting` judge a check by its entry in the list, so an entry that is
lost or wrong is a check nobody watches. `LISTED` states each entry by hand and never reads a
component, which makes it the independent side.

Run: uv run pytest hosts/tests/host_checks/test_expected_checks.py
"""

import os
import re
import subprocess
from datetime import datetime
from functools import cache
from itertools import pairwise
from typing import NamedTuple

import pytest
from _host_packages import HOSTS, package, shipped_text

from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES
from renderer.renderer_lib.host_checks import CHECK_LIST, producer_text

SERIES = re.compile(
    r'homelab_check_expected_deadline_seconds\{check="([^"]+)",severity="(\w+)"'
    r'(?:,own_rule="(\w+)")?\} (\d+)'
)
WRITES = re.compile(r"write_check_textfile|homelab_check_deadline_seconds")
# Its rule holds 7 minutes so that the unit's own hook pages first.
LEFT_OUT = {"homelab-claude-triage-poll.timer"}
RULES = K8S_ROLES / "observability" / "files" / "rules"
UNITS = "/usr/lib/systemd/system"


class Listed(NamedTuple):
    """What the list says of one check, and the hosts that list it."""

    hosts: tuple[str, ...]
    deadline_s: int
    severity: str = "warning"
    own_rule: str = ""


BOX, SERVER, PI = ("daniel-box",), ("daniel-server",), ("daniel-pi",)
NODES, PI5, EVERY = BOX + SERVER, ("daniel-pi5",), HOSTS
# One check per line rather than ruff's one argument per line, which keeps the table short.
# fmt: off
LISTED = {
    "aide-check": Listed(NODES, 626400, own_rule="AideCheckFailed"),
    "apt-autoremove": Listed(EVERY, 612000),
    "checkout-sync": Listed(NODES, 7200),
    "claude-clone-sync": Listed(NODES, 2100),
    "claude-config-render": Listed(BOX, 2700),
    "claude-dotfiles-mirror": Listed(NODES, 2100),
    "claude-dotfiles-sync": Listed(NODES, 2100),
    "claude-fanout-server-lander": Listed(BOX, 3300),
    "claude-guardrail-ack": Listed(NODES, 900),
    "claude-guardrail-audit": Listed(NODES, 900),
    "claude-memory-sync": Listed(BOX, 2100),
    "claude-otel-health": Listed(BOX, 1500),
    "claude-pipeline-timeline": Listed(BOX, 174900),
    "claude-update": Listed(NODES, 612000),
    "claude-weekly-summary": Listed(BOX, 608400),
    "claude-worktree-sweep": Listed(NODES, 1213500),
    "disk-health": Listed(BOX, 1500, "critical"),
    "docs-refresh": Listed(BOX, 46800),
    "dpkg-purge": Listed(EVERY, 612000),
    "etcd-restore-drill-egress-fence": Listed(SERVER, 3024000),
    "etcd-restore-drill-list-only": Listed(BOX, 691200),
    "etcd-restore-drill-vm": Listed(SERVER, 3024000, "critical"),
    "etcd-snapshot-offbox": Listed(BOX, 90000, "critical"),
    "firmware-update": Listed(BOX, 612000),
    "github-interaction-limit": Listed(BOX, 90000, own_rule="GitHubInteractionLimitNotArmed"),
    "github-ruleset-drift": Listed(BOX, 90000, own_rule="GitHubRulesetDrift"),
    "kubelet-shutdown-lock": Listed(NODES + PI5, 900, own_rule="KubeletShutdownLockMissing"),
    "loki-read-route-health": Listed(NODES, 7200),
    "longhorn-backup-health": Listed(BOX, 1500, "critical", own_rule="LonghornBackupHealthFailed"),
    "mkv-attachment-repair": Listed(BOX, 1500),
    "pi-audit-health": Listed(PI, 900, own_rule="PiAuditFailed"),
    "pi-journal-warnings-health": Listed(PI, 900),
    "pi-power-wake": Listed(PI, 900, own_rule="PiPowerWakeFailed"),
    "pi-sd-health": Listed(PI, 900, "critical"),
    "pi-watchdog-health": Listed(PI, 900, own_rule="PiWatchdogFailed"),
    "pi-wireguard": Listed(PI, 900, own_rule="PiWireguardFailed"),
    "recovery-kit": Listed(BOX, 90000),
    "renovate-agent": Listed(BOX, 100800),
    "renovate-lookups": Listed(BOX, 14400, own_rule="RenovateLookupsFailing"),
    "renovate-notify": Listed(BOX, 129600),
    "renovate-running": Listed(BOX, 14400, own_rule="RenovateStopped"),
    "rkhunter-check": Listed(EVERY, 612000, own_rule="RkhunterScanFailed"),
    "sd-card-health": Listed(PI5, 900, "critical"),
    "secret-rotation-audit": Listed(BOX, 90000),
    "sync-artifacts": Listed(BOX, 900),
    "systemd-units": Listed(EVERY, 900, own_rule="SystemdUnitsFailed"),
    "ucf-dist": Listed(EVERY, 10800),
    "ups-secondary-health": Listed(NODES, 1500, "critical"),
    "wired-gateway": Listed(NODES + PI5, 180, own_rule="WiredGatewayUnreachable"),
}
# fmt: on


def listed(host: str) -> dict[str, tuple[str, str, int]]:
    """Each check `host`'s package lists, with its severity, own rule and deadline."""
    return {
        check: (severity, own_rule, int(seconds))
        for check, severity, own_rule, seconds in SERIES.findall(
            shipped_text(host, CHECK_LIST)
        )
    }


@pytest.mark.parametrize("host", HOSTS)
def test_the_list_holds_each_check_with_its_severity_own_rule_and_deadline(host):
    assert listed(host) == {
        check: (want.severity, want.own_rule, want.deadline_s)
        for check, want in LISTED.items()
        if host in want.hosts
    }


def alerts_reading(check: str, origin: str) -> set[str]:
    """The alerts whose rule reads the verdict or the last run of `check` on `origin` by name."""
    selector = re.compile(
        r"homelab_check_(success|last_run_timestamp_seconds)"
        rf'\{{check="{check}",origin="{origin}"\}}'
    )
    found = set()
    for path in RULES.glob("*.yaml"):
        doc: dict = as_object(yaml_fast.safe_load(path.read_text()), path.name)
        for rule in doc["groups"][0]["rules"]:
            if "alert" in rule and selector.search(rule["expr"]):
                found.add(rule["alert"])
    return found


JUDGED = [(host, check) for check, want in LISTED.items() for host in want.hosts]


@pytest.mark.parametrize(("host", "check"), JUDGED)
def test_only_a_checks_own_rule_names_it(host, check):
    # CheckFailed leaves the verdict to `own_rule`, and the two general rules cover the rest.
    own_rule = LISTED[check].own_rule
    assert alerts_reading(check, host) == ({own_rule} if own_rule else set())


@pytest.mark.parametrize("host", HOSTS)
def test_each_host_lists_a_check_of_each_severity(host):
    # Each severity's copy of CheckNotReporting fires when a host lists no check of it.
    assert {severity for severity, _, _ in listed(host).values()} == {
        "critical",
        "warning",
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


@pytest.mark.parametrize(
    ("timer", "gap"),
    [
        ("OnCalendar=*:0/10\nAccuracySec=1s", 600),
        ("OnBootSec=1h\nOnUnitActiveSec=10080min", 604800),
        ("OnCalendar=*-*-01 11:20:00", 31 * 86400),
        ("OnCalendar=*-*-* 06,18:17:00", 43200),
        ("OnCalendar=*-*-* 13:00:00\nRandomizedDelaySec=5min", 86700),
    ],
)
def test_the_longest_gap_is_read_from_each_shape_of_timer(timer, gap):
    assert longest_gap_s(timer) == gap
