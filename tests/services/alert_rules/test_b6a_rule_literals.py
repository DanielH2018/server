"""The claude-code timers' NotReporting rules carry the deadline their producer renders, as literals.

`files/rules/host-checks.yaml` is plain YAML, so `ArtifactsSyncNotReporting`,
`OtlpDoorNotReporting` and each host's `ClaudeGuardrailAuditNotReporting` carry the deadline
twice: the `> N` of the stale-file arm and the `[Ns]` window of the absent_over_time arm. Each
producer script renders that deadline from the role default its timer's `OnCalendar` also
reads. A timer moved to a slower cadence without the rule would page on every healthy gap (M1
convention 1).
checkout-sync is Python, so its rules are pinned to the module's `DEADLINE_S` rather than a render.
The same pin for disk-health is `test_disk_health_rule_literals.py`.

Run: uv run pytest tests/services/alert_rules/test_b6a_rule_literals.py
"""

import json
import re

import checkout_sync
import pytest
from _helpers import K8S_ROLES
from _setup_render import render_component_text
from _shell_render import render_shell_script, shell_template_path
from jinja2 import StrictUndefined
from lib import yaml_fast
from lib.guard_jinja_env import template_env
from lib.json_types import as_object
from lib.render_guard import render_or_error
from validate.render_lib.shell import template_context

RULES = K8S_ROLES / "observability" / "files" / "rules" / "host-checks.yaml"
# A bare `>` comparison: `>=` and `==` are not the stale-file arm.
STALE_ARM = re.compile(r"(?<![<>=!])>(?!=)\s*(\d+)")
WINDOW = re.compile(r"absent_over_time\([^)]*\[(\d+)s\]\)")
# (alert, template, deadline variable in the render, cron-minute variable)
PRODUCERS = {
    "ArtifactsSyncNotReporting": (
        "sync-artifacts.sh.j2",
        "deadline_s",
        "claude_code_artifacts_sync_minute",
    ),
    "OtlpDoorNotReporting": (
        "claude-otel-health.sh.j2",
        "DEADLINE_S",
        "claude_code_telemetry_health_minute",
    ),
    "ClaudeGuardrailAuditNotReporting": (
        "claude-guardrail-audit.sh.j2",
        "DEADLINE_S",
        "claude_code_guardrail_audit_minute",
    ),
}


def rendered_deadline(alert: str, minute: str | None = None) -> int:
    """The deadline the alert's producer renders, at the role default or at `minute`."""
    template, name, var = PRODUCERS[alert]
    overrides = None if minute is None else {var: minute}
    body = render_shell_script(
        "components", "claude-code", template, overrides=overrides
    )
    [deadline] = re.findall(rf"^{name}=(\d+)$", body, re.M)
    return int(deadline)


def rule_exprs(alert: str) -> list[str]:
    """The expression of each rule with this alert name, one per host that carries it."""
    doc: dict = as_object(yaml_fast.safe_load(RULES.read_text()), RULES.name)
    [group] = doc["groups"]
    exprs = [r["expr"] for r in group["rules"] if r.get("alert") == alert]
    assert exprs, f"host-checks.yaml has no {alert} rule"
    return exprs


def literal_problems(alert: str, expr: str, deadline: int) -> list[str]:
    """Why the rule's two deadline literals differ from `deadline`, or nothing."""
    problems = []
    for name, found in (
        ("the `>` threshold", STALE_ARM.findall(expr)),
        ("the absent_over_time window", WINDOW.findall(expr)),
    ):
        if len(found) != 1:
            problems.append(f"{alert} has {len(found)} of {name}, not one")
        elif int(found[0]) != deadline:
            problems.append(
                f"{name} reads {found[0]}s, and the producer renders {deadline}"
            )
    return problems


@pytest.mark.parametrize("alert", sorted(PRODUCERS))
def test_literal_problems_is_clean_on_the_shipped_rule(alert):
    for expr in rule_exprs(alert):
        assert literal_problems(alert, expr, rendered_deadline(alert)) == []


def test_the_deadlines_are_the_two_periods_plus_300s_the_rules_were_written_for():
    assert rendered_deadline("ArtifactsSyncNotReporting") == 900
    assert rendered_deadline("OtlpDoorNotReporting") == 1500
    assert rendered_deadline("ClaudeGuardrailAuditNotReporting") == 900


@pytest.mark.parametrize("alert", sorted(PRODUCERS))
def test_literal_problems_is_flagged_when_the_cron_moves_without_the_rule(alert):
    # */30 renders 3900s. Rendering at the override proves the pin follows the variable.
    deadline = rendered_deadline(alert, "*/30")
    assert deadline == 3900
    for expr in rule_exprs(alert):
        assert literal_problems(alert, expr, deadline) == [
            f"the `>` threshold reads {rendered_deadline(alert)}s, and the producer renders 3900",
            f"the absent_over_time window reads {rendered_deadline(alert)}s, and the producer renders 3900",
        ]


@pytest.mark.parametrize("alert", sorted(PRODUCERS))
def test_a_cron_minute_that_is_not_every_n_is_refused_not_rendered_with_a_guess(alert):
    # The shared harness renders an undefined name as STUB; the refusal shows only under
    # StrictUndefined, as Ansible renders.
    template, _name, var = PRODUCERS[alert]
    path = shell_template_path("components", "claude-code", template)
    env = template_env(path.parent, undefined_cls=StrictUndefined)
    _, err = render_or_error(env, path.name, template_context(path, {var: "7,37"}))
    assert err and "_cron_minute_not_every_n" in err, err


def test_literal_problems_is_flagged_on_an_arm_the_rule_lost():
    alert = "OtlpDoorNotReporting"
    [shipped] = rule_exprs(alert)
    expr = re.sub(r"absent_over_time\((.*)\[1500s\]\)", r"absent(\1)", shipped)
    assert literal_problems(alert, expr, 1500) == [
        f"{alert} has 0 of the absent_over_time window, not one"
    ]


def ack_deadline(minute: str | None = None) -> int:
    """The deadline claude-guardrail-ack's rendered config carries, at the default or `minute`."""
    overrides = None if minute is None else {"claude_code_guardrail_ack_minute": minute}
    text = render_component_text(
        "claude-code", "claude-guardrail-ack.json.j2", overrides
    )
    return json.loads(text)["deadline_s"]


def test_the_ack_rules_carry_the_deadline_its_config_renders():
    assert ack_deadline() == 900
    for expr in rule_exprs("ClaudeGuardrailAckNotReporting"):
        assert literal_problems("ClaudeGuardrailAckNotReporting", expr, 900) == []


def test_the_ack_rules_are_flagged_when_its_timer_moves_without_them():
    deadline = ack_deadline("*/30")
    for expr in rule_exprs("ClaudeGuardrailAckNotReporting"):
        assert literal_problems("ClaudeGuardrailAckNotReporting", expr, deadline) == [
            "the `>` threshold reads 900s, and the producer renders 3900",
            "the absent_over_time window reads 900s, and the producer renders 3900",
        ]


def mirror_deadline(minute: str | None = None) -> int:
    """The deadline claude-dotfiles-mirror's rendered config carries, at the default or `minute`."""
    overrides = (
        None if minute is None else {"claude_code_dotfiles_mirror_minute": minute}
    )
    text = render_component_text(
        "claude-code", "claude-dotfiles-mirror.json.j2", overrides
    )
    return json.loads(text)["deadline_s"]


def test_the_mirror_rules_carry_the_deadline_its_config_renders():
    assert mirror_deadline() == 2100
    for expr in rule_exprs("ClaudeDotfilesMirrorNotReporting"):
        assert literal_problems("ClaudeDotfilesMirrorNotReporting", expr, 2100) == []


def test_the_mirror_rules_are_flagged_when_its_timer_moves_without_them():
    deadline = mirror_deadline("*/30")
    for expr in rule_exprs("ClaudeDotfilesMirrorNotReporting"):
        assert literal_problems("ClaudeDotfilesMirrorNotReporting", expr, deadline) == [
            "the `>` threshold reads 2100s, and the producer renders 3900",
            "the absent_over_time window reads 2100s, and the producer renders 3900",
        ]


def summary_deadline() -> int:
    """The deadline claude-weekly-summary's rendered config carries."""
    text = render_component_text("claude-code", "claude-weekly-summary.json.j2")
    return json.loads(text)["deadline_s"]


def test_the_weekly_summary_rules_carry_the_deadline_its_config_renders_is_clean():
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`claude-weekly-summary`, one post a week about the unattended runs)
    assert summary_deadline() == 608400
    for expr in rule_exprs("ClaudeWeeklySummaryNotReporting"):
        assert literal_problems("ClaudeWeeklySummaryNotReporting", expr, 608400) == []


def test_the_weekly_summary_rules_against_a_longer_deadline_are_flagged():
    for expr in rule_exprs("ClaudeWeeklySummaryNotReporting"):
        assert literal_problems("ClaudeWeeklySummaryNotReporting", expr, 1213200) == [
            "the `>` threshold reads 608400s, and the producer renders 1213200",
            "the absent_over_time window reads 608400s, and the producer renders 1213200",
        ]


def test_the_checkout_sync_rules_carry_its_deadline_on_every_host_is_clean():
    exprs = rule_exprs("CheckoutSyncNotReporting")
    assert any('origin="daniel-box"' in expr for expr in exprs)
    for expr in exprs:
        assert f'check="{checkout_sync.CHECK}"' in expr
        assert (
            literal_problems("CheckoutSyncNotReporting", expr, checkout_sync.DEADLINE_S)
            == []
        )


def test_the_checkout_sync_rules_against_a_shorter_deadline_are_flagged():
    for expr in rule_exprs("CheckoutSyncNotReporting"):
        assert literal_problems("CheckoutSyncNotReporting", expr, 3600) == [
            "the `>` threshold reads 7200s, and the producer renders 3600",
            "the absent_over_time window reads 7200s, and the producer renders 3600",
        ]
