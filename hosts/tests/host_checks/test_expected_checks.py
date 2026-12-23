"""Each host package lists every check its enabled timers write, as the per-check rules know it.

The per-check rules' own table (`_deadline_rows.py`) is the independent side: it names each check's
hosts and reads each deadline through its own parser.

Run: uv run pytest hosts/tests/host_checks/test_expected_checks.py
"""

import re

import pytest
from _deadline_rows import ROWS, RULES, hosts_of
from _host_packages import HOSTS, package, shipped_text

from lib import yaml_fast
from lib.json_types import as_object
from renderer.renderer_lib.host_checks import CHECK_LIST, producer_text

LISTED = re.compile(
    r'homelab_check_expected_deadline_seconds\{check="([^"]+)",severity="(\w+)"'
    r'(?:,own_rule="(\w+)")?\} (\d+)'
)
WRITES = re.compile(r"write_check_textfile|homelab_check_deadline_seconds")
# Its rule holds 7 minutes so that the unit's own hook pages first.
LEFT_OUT = {"homelab-claude-triage-poll.timer"}
# No per-check rule carries this check's deadline.
UNPAIRED = {"recovery-kit"}


def listed(host: str) -> dict[str, tuple[str, str, int]]:
    """Each check `host`'s package lists, with its severity, own rule and deadline."""
    return {
        check: (severity, own_rule, int(seconds))
        for check, severity, own_rule, seconds in LISTED.findall(
            shipped_text(host, CHECK_LIST)
        )
    }


def severities() -> dict[tuple[str, str], dict[str, str]]:
    """The severity of each per-check alert, by origin and check."""
    found: dict[tuple[str, str], dict[str, str]] = {}
    for path in RULES.glob("*.yaml"):
        doc: dict = as_object(yaml_fast.safe_load(path.read_text()), path.name)
        for rule in doc["groups"][0]["rules"]:
            expr = rule["expr"]
            selected = re.search(r'\{check="([^"]+)",origin="([^"]+)"\}', expr)
            if "alert" in rule and selected and "homelab_check_" in expr:
                check, origin = selected.groups()
                found.setdefault((origin, check), {})[rule["alert"]] = rule["labels"][
                    "severity"
                ]
    return found


@pytest.mark.parametrize("host", HOSTS)
def test_the_list_holds_each_check_with_the_deadline_its_rule_carries(host):
    rows = {
        row.check: row.deadline(row.check, None)
        for row in ROWS
        if host in hosts_of(row.hosts) and row.check != "claude-triage-poll"
    }
    got = {check: entry[2] for check, entry in listed(host).items()}
    assert rows
    assert {c: s for c, s in got.items() if c not in UNPAIRED} == rows


@pytest.mark.parametrize("host", HOSTS)
def test_each_severity_and_own_rule_matches_the_per_check_alerts(host):
    known = severities()
    checks = listed(host)
    # Each severity's copy of CheckNotReporting fires when a host lists no check of it.
    assert {severity for severity, _, _ in checks.values()} == {"critical", "warning"}
    for check, (severity, own_rule, _) in checks.items():
        alerts = dict(known[host, check])
        if own_rule:
            assert own_rule in alerts, check
            del alerts[own_rule]
        assert set(alerts.values()) == {severity}, check


@pytest.mark.parametrize("host", HOSTS)
def test_every_enabled_timer_that_writes_a_check_is_listed(host):
    built = package(host)
    writers = {
        timer
        for timer in built.enable_links()
        if timer.endswith(".timer")
        and f"/usr/lib/systemd/system/{timer.removesuffix('.timer')}.service"
        in built.files
        and WRITES.search(producer_text(built, timer))
    }
    declared = {entry["timer"] for entry in built.checks.values()}
    assert declared
    assert declared == writers - LEFT_OUT
