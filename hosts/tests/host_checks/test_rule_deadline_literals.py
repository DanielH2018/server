"""Every NotReporting rule carries the deadline its producer renders, as two literals.

`_deadline_rows.py` holds one row per producer. `literal_problems` is the one parser for the
`>` threshold, the absent_over_time window, the `check` label and the present_over_time history
guard, and `row_problems` adds the hosts the producer runs on.

Run: uv run pytest hosts/tests/host_checks/test_rule_deadline_literals.py
"""

import re

import pytest
from _deadline_rows import (
    ROWS,
    RULES,
    Row,
    Armed,
    rule_exprs,
    retention_s,
    Shipping,
    hosts_of,
    unit,
)
from _shell_render import shell_template_path
from jinja2 import StrictUndefined
from lib.guard_jinja_env import template_env
from lib.render_guard import render_or_error
from validate.render_lib.shell import template_context

# A bare `>` comparison: `>=` and `==` are not the stale-file arm.
STALE_ARM = re.compile(r"(?<![<>=!])>(?!=)\s*(\d+)")
WINDOW = re.compile(r"absent_over_time\([^)]*\[(\d+)s\]\)")
HISTORY = re.compile(r"present_over_time\([^)]*\[(\d+)s\]\)")
HEARTBEAT = "absent_over_time(homelab_check_last_run_timestamp_seconds"
# node-exporter's sidecars compute DEADLINE_S as INTERVAL_S x 5 at run time, from the env the
# DaemonSet sets, so no file the table can read renders the number.
UNROWED = frozenset(
    {
        "IscsiSessionsNotReporting",
        "GhcrMirrorPullNotReporting",
        "DockerhubMirrorPullNotReporting",
    }
)


def literal_problems(
    expr: str, check: str, deadline: int, retention: int, guarded: bool
) -> list[str]:
    """Why the rule's literals differ from its producer's deadline, or nothing.

    A `guarded` rule carries exactly one history guard on its absent arm, so it stays quiet
    until the producer has written once. The guard must outlast the deadline, or the arm can
    never fire, and fit inside Prometheus's retention, or the history it reads is already gone.
    A rule that is not `guarded` carries no guard.
    """
    problems = []
    for name, found in (
        ("the `>` threshold", STALE_ARM.findall(expr)),
        ("the absent_over_time window", WINDOW.findall(expr)),
    ):
        if len(found) != 1:
            problems.append(f"{len(found)} of {name}, not one")
        elif int(found[0]) != deadline:
            problems.append(
                f"{name} reads {found[0]}s, and the producer renders {deadline}"
            )
    checks = set(re.findall(r'check="([^"]+)"', expr))
    if checks != {check}:
        problems.append(f"reads check {sorted(checks)}, not {check}")
    history = [int(s) for s in HISTORY.findall(expr)]
    if guarded and not (len(history) == 1 and deadline < history[0] <= retention):
        problems.append(
            f"the history guard reads {history}, not one window between the "
            f"{deadline}s deadline and the {retention}s retention"
        )
    elif not guarded and history:
        problems.append(f"carries a history guard {history} its row does not declare")
    return problems


def row_problems(row: Row, rules: dict[str, tuple[tuple[str, str], ...]]) -> list[str]:
    """Why the row's rules miss a host its producer runs on, or carry a wrong literal."""
    hosts = sorted(hosts_of(row.hosts))
    problems = [
        f"{alert} runs on {origins}, and the producer on {hosts}"
        for alert in filter(None, (row.alert, row.paired))
        if (origins := sorted(o for o, _ in rules.get(alert, ()))) != hosts
    ]
    deadline = row.deadline(row.check, None)
    retention = retention_s()
    for origin, expr in rules.get(row.alert, ()):
        problems += [
            f"{row.alert} on {origin}: {problem}"
            for problem in literal_problems(
                expr, row.check, deadline, retention, row.guarded
            )
        ]
    return problems


ROW_IDS = [row.alert for row in ROWS]
MOVED = [row for row in ROWS if row.moved]


@pytest.mark.parametrize("row", ROWS, ids=ROW_IDS)
def test_row_problems_is_clean_on_the_shipped_rules(row):
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`claude-weekly-summary`, one post a week about the unattended runs)
    assert row_problems(row, rule_exprs(row.rules)) == []


@pytest.mark.parametrize("row", ROWS, ids=ROW_IDS)
def test_row_problems_is_flagged_on_a_threshold_that_drifted(row):
    deadline = row.deadline(row.check, None)
    rules = dict(rule_exprs(row.rules))
    (origin, expr), *rest = rules[row.alert]
    drifted = expr.replace(f"> {deadline}", f"> {deadline + 60}")
    rules[row.alert] = ((origin, drifted), *rest)
    assert row_problems(row, rules) == [
        f"{row.alert} on {origin}: the `>` threshold reads {deadline + 60}s, "
        f"and the producer renders {deadline}"
    ]


def test_the_rows_cover_every_rule_on_a_heartbeat_textfile():
    found = {
        alert
        for path in RULES.glob("*.yaml")
        for alert, pairs in rule_exprs(path.name).items()
        if any(HEARTBEAT in expr for _, expr in pairs)
    }
    assert UNROWED <= found
    assert found - UNROWED == set(ROW_IDS)
    assert len(ROW_IDS) == len(set(ROW_IDS))


SHIPPED = """(
    time() - homelab_check_last_run_timestamp_seconds{check="c",origin="h"} > 900
  or
    (
        absent_over_time(homelab_check_last_run_timestamp_seconds{check="c",origin="h"}[900s])
      and on ()
        present_over_time(homelab_check_last_run_timestamp_seconds{check="c",origin="h"}[2419200s])
    )
)"""


UNGUARDED = SHIPPED.replace(
    """
      and on ()
        present_over_time(homelab_check_last_run_timestamp_seconds{check="c",origin="h"}[2419200s])""",
    "",
)


@pytest.mark.parametrize(("expr", "guarded"), [(SHIPPED, True), (UNGUARDED, False)])
def test_literal_problems_is_clean_on_a_rule_at_the_deadline(expr, guarded):
    assert literal_problems(expr, "c", 900, 2592000, guarded) == []


@pytest.mark.parametrize(
    ("expr", "guarded", "problem"),
    [
        (
            UNGUARDED,
            True,
            "the history guard reads [], not one window between the 900s deadline "
            "and the 2592000s retention",
        ),
        (SHIPPED, False, "carries a history guard [2419200] its row does not declare"),
    ],
)
def test_literal_problems_is_flagged_on_a_guard_its_row_does_not_match(
    expr, guarded, problem
):
    assert literal_problems(expr, "c", 900, 2592000, guarded) == [problem]


def test_row_problems_is_flagged_on_a_guarded_rule_that_lost_its_guard():
    [row] = [r for r in ROWS if r.alert == "AptAutoremoveNotReporting"]
    rules = dict(rule_exprs(row.rules))
    rules[row.alert] = tuple(
        (origin, re.sub(r"and on \(\)\s+present_over_time\(.*\]\)", "", expr))
        if origin == "daniel-pi"
        else (origin, expr)
        for origin, expr in rules[row.alert]
    )
    assert row_problems(row, rules) == [
        "AptAutoremoveNotReporting on daniel-pi: the history guard reads [], not one "
        "window between the 612000s deadline and the 2592000s retention"
    ]


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        (
            "> 900",
            "> 1200",
            "the `>` threshold reads 1200s, and the producer renders 900",
        ),
        (
            "[900s]",
            "[600s]",
            "the absent_over_time window reads 600s, and the producer renders 900",
        ),
        ("absent_over_time", "absent", "0 of the absent_over_time window, not one"),
        ("> 900", "> 900 > 900", "2 of the `>` threshold, not one"),
        (
            'check="c",origin="h"}[900s]',
            'check="d",origin="h"}[900s]',
            "reads check ['c', 'd'], not c",
        ),
        (
            "[2419200s]",
            "[600s]",
            "the history guard reads [600], not one window between the 900s deadline "
            "and the 2592000s retention",
        ),
        (
            "[2419200s]",
            "[2678400s]",
            "the history guard reads [2678400], not one window between the 900s deadline "
            "and the 2592000s retention",
        ),
    ],
)
def test_literal_problems_is_flagged(old, new, problem):
    assert literal_problems(SHIPPED.replace(old, new), "c", 900, 2592000, True) == [
        problem
    ]


@pytest.mark.parametrize(
    ("alert", "change", "problem"),
    [
        (
            "RkhunterScanNotReporting",
            lambda pairs: pairs + (("daniel-pi", pairs[0][1]),),
            "RkhunterScanNotReporting runs on ['daniel-box', 'daniel-pi', 'daniel-pi', "
            "'daniel-server'], and the producer on ['daniel-box', 'daniel-pi', 'daniel-server']",
        ),
        (
            "AideCheckNotReporting",
            lambda pairs: pairs + (("daniel-pi", pairs[0][1]),),
            "AideCheckNotReporting runs on ['daniel-box', 'daniel-pi', 'daniel-server'], "
            "and the producer on ['daniel-box', 'daniel-server']",
        ),
        (
            "KubeletShutdownLockMissing",
            lambda pairs: pairs[:1],
            "KubeletShutdownLockMissing runs on ['daniel-box'], "
            "and the producer on ['daniel-box', 'daniel-server']",
        ),
    ],
)
def test_row_problems_is_flagged_on_a_rule_set_that_misses_the_producers_hosts(
    alert: str, change, problem
):
    row = next(r for r in ROWS if alert in (r.alert, r.paired))
    rules = dict(rule_exprs(row.rules))
    rules[alert] = change(rules[alert])
    assert row_problems(row, rules) == [problem]


def test_the_host_derivations_find_their_named_hosts():
    # Non-vacuity: a derivation that found no host would hold the rules to an empty set.
    assert hosts_of(Shipping("homelab-aide-check.timer")) == {
        "daniel-box",
        "daniel-server",
    }
    assert hosts_of(Armed(("claude_code_agent_user_enabled",))) == {
        "daniel-box",
        "daniel-server",
    }
    assert hosts_of(Armed(("claude_code_triage_enabled",))) == {"daniel-box"}


@pytest.mark.parametrize("row", MOVED, ids=[row.alert for row in MOVED])
def test_a_deadline_follows_its_period(row):
    overrides, deadline = row.moved
    assert row.deadline(row.check, overrides) == deadline


@pytest.mark.parametrize(
    ("template", "var"),
    [
        ("sync-artifacts.sh.j2", "claude_code_artifacts_sync_minute"),
        ("claude-otel-health.sh.j2", "claude_code_telemetry_health_minute"),
        ("claude-guardrail-audit.sh.j2", "claude_code_guardrail_audit_minute"),
    ],
)
def test_a_cron_minute_that_is_not_every_n_is_refused_not_rendered_with_a_guess(
    template, var
):
    # The shared harness renders an undefined name as STUB; the refusal shows only under
    # StrictUndefined, as Ansible renders.
    path = shell_template_path("components", "claude-code", template)
    env = template_env(path.parent, undefined_cls=StrictUndefined)
    _, err = render_or_error(env, path.name, template_context(path, {var: "7,37"}))
    assert err and "_cron_minute_not_every_n" in err, err


def test_a_period_that_is_not_minutes_is_refused_not_rendered_with_a_guess():
    with pytest.raises(Exception, match="claude_code_timer_period_not_minutes"):
        unit("claude-code", "claude-memory-sync.service.j2")(
            "claude-memory-sync", {"claude_code_memory_sync_interval": "1h"}
        )
