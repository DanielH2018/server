"""The claude_code timers' NotReporting rules carry the deadline their unit renders, as literals.

`files/rules/host-checks.yaml` is plain YAML, so each `Claude<Check>NotReporting` rule names
its deadline twice: the `>` threshold of the stale-file arm and the `[Ns]` window of the
absent_over_time arm. Each unit renders the deadline from its own timer period through
`hosts/components/claude-code/templates/timer-textfile.j2`. A timer moved to a slower period
without its rule would page on every healthy gap (M1 convention 1).

The rules also name exactly the hosts whose inventory arms each timer. A host that arms one
with no rule writes a file nothing watches, and a rule left on a host that disarmed it pages
forever, so `ARMED_BY` derives the set from the same flags the install tasks gate on.

Run: uv run pytest hosts/tests/claude_code/test_claude_timer_rule_literals.py
"""

import re

import pytest
from _helpers import (
    K8S_ROLES,
    load_defaults,
)
from _setup_render import CLAUDE_CODE, render_component_text
from docs.fragment_readers import hosts_listing_component
from lib import yaml_fast
from lib.estate import host_vars, shared_vars
from lib.json_types import as_object

RULES = K8S_ROLES / "observability" / "files" / "rules" / "host-checks.yaml"
# A bare `>` comparison: `>=` and `==` are not the stale-file arm.
STALE_ARM = re.compile(r"(?<![<>=!])>(?!=)\s*(\d+)")
WINDOW = re.compile(r"absent_over_time\([^)]*\[(\d+)s\]\)")
UNIT_DEADLINE = re.compile(r'write_check_textfile (\S+) 1 "\$\(date \+%%s\)" (\d+)')

# Alert -> (the unit template that writes its check, the check label, the period variable).
# A `_minute` variable is an OnCalendar `*/N`; every other is an `<N>min` timespan.
PRODUCERS = {
    "ClaudeCloneSyncNotReporting": (
        "claude-clone-sync.service.j2",
        "claude-clone-sync",
        "claude_code_agent_clone_sync_interval",
    ),
    "ClaudeWorktreeSweepNotReporting": (
        "claude-worktree-sweep.service.j2",
        "claude-worktree-sweep",
        "claude_code_agent_worktree_sweep_interval",
    ),
    "ClaudeDotfilesSyncNotReporting": (
        "claude-dotfiles-sync.service.j2",
        "claude-dotfiles-sync",
        "claude_code_agent_dotfiles_sync_interval",
    ),
    "ClaudeMemorySyncNotReporting": (
        "claude-memory-sync.service.j2",
        "claude-memory-sync",
        "claude_code_memory_sync_interval",
    ),
    "ClaudeTriagePollNotReporting": (
        "claude-triage-poll.service.j2",
        "claude-triage-poll",
        "claude_code_triage_poll_interval",
    ),
    "ClaudeFanoutLanderNotReporting": (
        "claude-fanout-server-lander.service.j2",
        "claude-fanout-server-lander",
        "claude_code_fanout_server_lander_interval",
    ),
    "ClaudePipelineTimelineNotReporting": (
        "claude-pipeline-timeline.service.j2",
        "claude-pipeline-timeline",
        "claude_code_pipeline_timeline_interval",
    ),
    "ClaudeConfigRenderNotReporting": (
        "../units/homelab-claude-config-render.service.j2",
        "claude-config-render",
        "claude_code_dotfiles_mirror_minute",
    ),
}


def period_value(var: str, minutes: int) -> str:
    """`minutes` in the shape the period variable `var` takes."""
    return f"*/{minutes}" if var.endswith("_minute") else f"{minutes}min"


def rendered_deadline(alert: str, period: str | None = None) -> int:
    """The deadline the alert's unit renders, at the role default or at `period`."""
    template, check, var = PRODUCERS[alert]
    overrides = {} if period is None else {var: period}
    found = dict(
        UNIT_DEADLINE.findall(render_component_text("claude-code", template, overrides))
    )
    assert check in found, f"{template} no longer writes the {check} textfile"
    return int(found[check])


def rule_exprs(alert: str) -> list[str]:
    """The expression of every rule with this alert name, one per host."""
    rules: dict = as_object(yaml_fast.safe_load(RULES.read_text()), "host-checks.yaml")
    [group] = rules["groups"]
    exprs = [r["expr"] for r in group["rules"] if r.get("alert") == alert]
    assert exprs, f"host-checks.yaml has no {alert} rule"
    return exprs


def literal_problems(expr: str, deadline: int) -> list[str]:
    """Why the rule's two deadline literals differ from `deadline`, or nothing."""
    problems = []
    for name, found in (
        ("the `>` threshold", STALE_ARM.findall(expr)),
        ("the absent_over_time window", WINDOW.findall(expr)),
    ):
        if len(found) != 1:
            problems.append(f"{len(found)} of {name}, not one")
        elif int(found[0]) != deadline:
            problems.append(
                f"{name} reads {found[0]}s, and the unit renders {deadline}"
            )
    return problems


@pytest.mark.parametrize("alert", sorted(PRODUCERS))
def test_literal_problems_is_clean_on_the_shipped_rule(alert):
    deadline = rendered_deadline(alert)
    for expr in rule_exprs(alert):
        assert literal_problems(expr, deadline) == []


def test_the_deadlines_are_two_periods_plus_the_run_timeout_plus_300s():
    assert {alert: rendered_deadline(alert) for alert in PRODUCERS} == {
        "ClaudeCloneSyncNotReporting": 2100,
        "ClaudeWorktreeSweepNotReporting": 1213500,
        "ClaudeDotfilesSyncNotReporting": 2100,
        "ClaudeMemorySyncNotReporting": 2100,
        "ClaudeTriagePollNotReporting": 660,
        "ClaudeFanoutLanderNotReporting": 3300,
        "ClaudePipelineTimelineNotReporting": 174900,
        "ClaudeConfigRenderNotReporting": 2700,
    }


ARMED_BY = {
    "ClaudeCloneSyncNotReporting": ("claude_code_agent_user_enabled",),
    "ClaudeWorktreeSweepNotReporting": ("claude_code_agent_user_enabled",),
    "ClaudeDotfilesSyncNotReporting": (
        "claude_code_agent_user_enabled",
        "claude_code_agent_dotfiles",
    ),
    "ClaudeMemorySyncNotReporting": ("claude_code_memory_sync_enabled",),
    "ClaudeTriagePollNotReporting": ("claude_code_triage_enabled",),
    "ClaudeFanoutLanderNotReporting": ("claude_code_fanout_server_lander_enabled",),
    "ClaudePipelineTimelineNotReporting": ("claude_code_pipeline_timeline_enabled",),
    "ClaudeConfigRenderNotReporting": ("claude_code_config_render_enabled",),
}


def armed_hosts(alert: str) -> set[str]:
    """The claude-code hosts whose inventory arms the alert's timer: defaults < group < host."""
    base = {**load_defaults(CLAUDE_CODE), **shared_vars()}
    armed = set()
    for host in hosts_listing_component("claude-code"):
        merged = {**base, **(host_vars(host))}
        flags = [merged[f] for f in ARMED_BY[alert]]
        assert all(isinstance(f, bool) for f in flags), (host, alert, flags)
        if all(flags):
            armed.add(host)
    return armed


def rule_origins(alert: str) -> set[str]:
    return {re.findall(r'origin="([^"]+)"', e)[0] for e in rule_exprs(alert)}


def origin_problems(alert: str, armed: set[str], origins: set[str]) -> list[str]:
    """Why the alert's rules do not name exactly the hosts that arm its timer, or nothing."""
    problems = [
        f"{alert}: {host} arms the timer, and no rule watches its file"
        for host in sorted(armed - origins)
    ]
    problems += [
        f"{alert}: {host} does not arm the timer, so its rule pages forever; delete it"
        for host in sorted(origins - armed)
    ]
    return problems


@pytest.mark.parametrize("alert", sorted(PRODUCERS))
def test_origin_problems_is_clean_on_the_shipped_rules(alert):
    assert origin_problems(alert, armed_hosts(alert), rule_origins(alert)) == []


def test_the_syncs_are_armed_on_both_agent_hosts():
    """Non-vacuity: the derivation finds the two hosts the agent user runs on."""
    assert armed_hosts("ClaudeCloneSyncNotReporting") == {"daniel-box", "daniel-server"}
    assert armed_hosts("ClaudeTriagePollNotReporting") == {"daniel-box"}


def test_origin_problems_is_flagged_for_an_armed_host_with_no_rule():
    assert origin_problems("X", {"daniel-box", "daniel-server"}, {"daniel-box"}) == [
        "X: daniel-server arms the timer, and no rule watches its file"
    ]


def test_origin_problems_is_flagged_for_a_rule_on_a_disarmed_host():
    assert origin_problems("X", {"daniel-box"}, {"daniel-box", "daniel-server"}) == [
        "X: daniel-server does not arm the timer, so its rule pages forever; delete it"
    ]


@pytest.mark.parametrize("alert", sorted(PRODUCERS))
def test_literal_problems_is_flagged_when_the_period_moves_without_the_rule(alert):
    shipped = rendered_deadline(alert)
    moved = rendered_deadline(alert, period_value(PRODUCERS[alert][2], 30))
    assert moved == shipped + 2 * (1800 - _default_period_s(alert))
    [expr, *_] = rule_exprs(alert)
    assert literal_problems(expr, moved) == [
        f"the `>` threshold reads {shipped}s, and the unit renders {moved}",
        f"the absent_over_time window reads {shipped}s, and the unit renders {moved}",
    ]


def _default_period_s(alert: str) -> int:
    _, _, var = PRODUCERS[alert]
    value = load_defaults(CLAUDE_CODE)[var]
    return 60 * int(value.removeprefix("*/").removesuffix("min"))


def test_a_period_that_is_not_minutes_is_refused_not_rendered_with_a_guess():
    with pytest.raises(Exception, match="claude_code_timer_period_not_minutes"):
        rendered_deadline("ClaudeMemorySyncNotReporting", "1h")
