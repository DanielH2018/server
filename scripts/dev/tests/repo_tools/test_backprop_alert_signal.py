from datetime import UTC, datetime

from dev.backprop_lib import alert_signal, register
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
