from datetime import UTC, datetime

from _backprop_fakes import FakeFindings

from dev.backprop_lib import alert_signal, register
from dev.backprop_lib.register import Issue
from diagnostics.probe_lib.alerts import Episode
from lib import yaml_fast
from lib.json_types import as_object

STEP = 60
NOW = datetime(2026, 12, 2, tzinfo=UTC).timestamp()
DAY = 86400.0


def _ep(
    name: str,
    first: float,
    last: float,
    service: str = "svc",
    severity: str = "warning",
    shadow: bool = False,
) -> Episode:
    return {
        "alertname": name,
        "service": service,
        "severity": severity,
        "shadow": shadow,
        "first_s": first,
        "last_s": last,
        "samples": 1,
    }


def _cleared(name: str, n: int, lasted: float = 1800, **kw) -> list[Episode]:
    return [
        _ep(name, NOW - DAY * (i + 1), NOW - DAY * (i + 1) + lasted, **kw)
        for i in range(n)
    ]


def test_an_alert_under_its_budget_is_not_a_gap():
    assert alert_signal.find_gaps(_cleared("FooDown", 4), NOW, STEP) == []


def test_a_critical_security_alert_has_the_tighter_budget_and_is_the_operators():
    episodes = _cleared("FooDown", 2, service="authelia", severity="critical")
    [gap] = alert_signal.find_gaps(episodes, NOW, STEP)
    assert (gap.budget, gap.reserve, gap.domain) == (2, True, "security")


def test_one_step_blips_shadow_alerts_and_alerts_firing_now_are_left_out():
    blips = [_ep("Blip", NOW - DAY * i, NOW - DAY * i) for i in range(1, 7)]
    shadow = _cleared("Shadowed", 6, shadow=True)
    live = [*_cleared("Live", 6), _ep("Live", NOW - 600, NOW - 30)]
    assert alert_signal.find_gaps(blips + shadow + live, NOW, STEP) == []


def test_a_warning_too_short_to_post_does_not_count():
    posts_after = alert_signal.WARNING_POSTS_AFTER_S
    short = _cleared("Short", 6, lasted=posts_after - STEP)
    posted = _cleared("Posted", 5, lasted=posts_after)
    [gap] = alert_signal.find_gaps(short + posted, NOW, STEP)
    assert gap.name == "Posted"


def test_a_critical_comes_before_a_warning_further_over_its_budget():
    episodes = [
        *_cleared("Warns", 6),
        *_cleared("Rings", 2, lasted=STEP, severity="critical"),
    ]
    gaps = alert_signal.find_gaps(episodes, NOW, STEP)
    assert [g.name for g in gaps] == ["Rings", "Warns"]


LOG_RULES = register.REPO / "k8s/roles/loki-homelab/files/rules/homelab-logs.yaml"
# The critical log rules whose recurrence is a fault to fix, so it is filed.
FILED_CRITICALS = {"HostFilesystemRemountedReadOnly", "WarningUnresolved"}


def test_a_log_alert_is_a_gap_unless_it_reports_a_security_event():
    filed = _cleared("HostLogErrors", 5, service="host-syslog")
    unfiled = [
        e
        for name in alert_signal.UNFILED_ALERTS
        for e in _cleared(name, 6, severity="critical")
    ]
    [gap] = alert_signal.find_gaps(filed + unfiled, NOW, STEP)
    assert gap.name == "HostLogErrors"


def test_every_critical_log_rule_is_named_as_filed_or_unfiled():
    doc: dict = as_object(yaml_fast.safe_load(LOG_RULES.read_text()), "log rules")
    [group] = doc["groups"]
    names = {rule["alert"] for rule in group["rules"]}
    critical = {
        rule["alert"]
        for rule in group["rules"]
        if rule["labels"]["severity"] == "critical"
    }
    assert critical - alert_signal.UNFILED_ALERTS == FILED_CRITICALS
    assert alert_signal.UNFILED_ALERTS <= names


def test_one_check_of_a_general_rule_cites_the_rule_and_keeps_its_own_finding():
    texts = {"k8s/roles/o/files/rules/checks.yaml": "groups:\n  - alert: CheckFailed\n"}
    episodes = [
        *_cleared("CheckFailed/docs-refresh", 5),
        *_cleared("CheckFailed/ucf-dist", 4),
    ]
    [gap] = alert_signal.find_gaps(episodes, NOW, STEP, texts)
    assert gap.name == "CheckFailed/docs-refresh"
    assert gap.cite == "k8s/roles/o/files/rules/checks.yaml:2"


def test_rule_source_cites_the_exact_alert_and_not_a_longer_name():
    texts = {
        "k8s/roles/o/files/rules/a.yaml": "  - alert: FooDownSlow\n",
        "k8s/roles/o/files/rules/hosts.yaml": "groups:\n  - alert: FooDown\n",
    }
    assert (
        alert_signal.rule_source("FooDown", texts)
        == "k8s/roles/o/files/rules/hosts.yaml:2"
    )


def _own(closed="2026-11-20"):
    title = f"FooDown (svc){register.TITLE_SUFFIXES['alerts']}"
    return Issue(7, title, "fixed", closed)


def test_a_fix_is_confirmed_once_a_whole_window_after_it_stayed_under_budget():
    held = alert_signal.fixes_to_confirm([_own()], _cleared("FooDown", 4), NOW, STEP)
    assert [(h.issue.number, h.episodes, h.budget) for h in held] == [(7, 4, 5)]


def test_a_fix_is_not_judged_before_a_whole_window_has_passed():
    assert (
        alert_signal.fixes_to_confirm([_own(closed="2026-11-28")], [], NOW, STEP) == []
    )


def test_a_fix_whose_alert_reached_its_budget_again_is_not_confirmed():
    assert (
        alert_signal.fixes_to_confirm([_own()], _cleared("FooDown", 5), NOW, STEP) == []
    )


def test_a_fix_is_not_confirmed_while_its_alert_fires_or_for_a_finding_a_person_titled():
    live = [_ep("FooDown", NOW - 600, NOW - 30)]
    assert alert_signal.fixes_to_confirm([_own()], live, NOW, STEP) == []
    human = Issue(8, "FooDown fired often", "fixed", "2026-11-20")
    assert alert_signal.fixes_to_confirm([human], [], NOW, STEP) == []


def test_the_held_comment_opens_with_the_marker_the_next_run_looks_for():
    held = alert_signal.fixes_to_confirm([_own()], [], NOW, STEP)
    assert alert_signal.held_comment(held[0], NOW).startswith(register.HELD_MARKER)


def test_new_findings_and_regressions_are_filed_ahead_of_a_held_fix_comment():
    findings = FakeFindings(
        {
            "BarDown": [Issue(9, "BarDown (svc) fires", "open", None)],
            "BazDown": [Issue(8, "BazDown (svc) fires", "fixed", "2026-11-20")],
            register.SOURCE: [_own()],
        }
    )
    episodes = [
        e for name in ("BarDown", "BazDown", "NewDown") for e in _cleared(name, 5)
    ]
    budget = register.Budget(writes=4, file=True)
    alert_signal.settle_episodes(episodes, STEP, budget, NOW, findings)
    suffix = register.TITLE_SUFFIXES["alerts"]
    assert sorted(findings.writes[:2]) == [
        ("open", f"BazDown (svc){suffix}"),
        ("open", f"NewDown (svc){suffix}"),
    ]
    assert findings.writes[2:] == [("comment", "7"), ("touch", "9")]
