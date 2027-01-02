"""Which alerts post on one bad reading, and which rows of the two tables are refused.

Run: uv run pytest scripts/validate/tests/alerts/test_validate_alert_retries.py
"""

from dataclasses import replace

import pytest
import yaml

from validate import alert_rules
from validate.validate_lib.alert_retries import retry_problems

ALERTMANAGER = yaml.safe_dump(
    {
        "route": {
            "receiver": "critical",
            "group_wait": "30s",
            "routes": [
                {
                    "matchers": ['service="daniel-pi0"'],
                    "routes": [
                        {"receiver": "critical", "matchers": ['severity="critical"']},
                        {"receiver": "warning", "group_wait": "15m"},
                    ],
                }
            ],
        }
    }
)


def _problems(tmp_path, rule, confirmed=None, single_reading=None, config=ALERTMANAGER):
    path = tmp_path / "demo.yaml"
    path.write_text(yaml.safe_dump({"groups": [{"name": "demo", "rules": [rule]}]}))
    return retry_problems([path], config, confirmed or {}, {})


def _rule(severity, expr, hold=None):
    rule = {"alert": "Demo", "expr": expr, "labels": {"severity": severity}}
    return rule | ({"for": hold} if hold else {})


@pytest.mark.parametrize(
    "rule",
    [
        pytest.param(_rule("critical", "up == 0", "2m"), id="held"),
        pytest.param(_rule("warning", "up == 0"), id="group-wait"),
        pytest.param(
            _rule("warning", 'absent_over_time({job="k8s"}[3h])'), id="absence"
        ),
        pytest.param(
            _rule("warning", "max_over_time(up[5m]) > 0"), id="window-inside-the-wait"
        ),
        pytest.param(
            _rule("warning", "homelab_check_success == 0", "10m"), id="held-verdict"
        ),
    ],
)
def test_a_rule_that_outlasts_one_reading_is_clean(tmp_path, rule):
    assert _problems(tmp_path, rule) == []


@pytest.mark.parametrize(
    "rule",
    [
        pytest.param(_rule("critical", "up == 0"), id="critical-with-no-hold"),
        pytest.param(_rule("critical", "up == 0", "30s"), id="hold-of-one-reading"),
        pytest.param(
            _rule("warning", "sum(increase(errors_total[1h])) > 0", "5m"),
            id="window-longer-than-the-wait",
        ),
        pytest.param(
            _rule("warning", "max_over_time((a - b)[1h:1m]) > 0"), id="subquery"
        ),
        pytest.param(
            _rule("warning", 'homelab_check_success{check="daily"} == 0'),
            id="verdict-of-a-daily-check",
        ),
        pytest.param(
            _rule("warning", "homelab_systemd_unit_failed == 1", "10m"),
            id="held-unit-failure",
        ),
    ],
)
def test_a_rule_that_one_reading_can_post_is_flagged(tmp_path, rule):
    [problem] = _problems(tmp_path, rule)
    assert problem.startswith("demo.yaml: Demo posts on one bad reading")


def test_a_warning_route_with_no_wait_of_its_own_is_flagged(tmp_path):
    config = ALERTMANAGER.replace("15m", "30s")
    assert _problems(tmp_path, _rule("warning", "up == 0"), config=config)


def test_a_named_rule_is_clean_and_its_row_is_flagged_once_nothing_needs_it(tmp_path):
    row = {"Demo": "why"}
    assert _problems(tmp_path, _rule("critical", "up == 0"), row) == []
    [problem] = _problems(tmp_path, _rule("critical", "up == 0", "2m"), row)
    assert "Demo is named, and no rule" in problem


def test_the_alert_rule_check_reads_the_wait_from_the_rendered_route():
    rendered = alert_rules.renders()
    config = rendered.files["alertmanager.yml"]
    assert "group_wait: 15m" in config
    changed = config.replace("group_wait: 15m", "group_wait: 30s")
    files = {**rendered.files, "alertmanager.yml": changed}
    problems = alert_rules.check_tree(
        run=lambda argv: (0, "SUCCESS"), render=lambda: replace(rendered, files=files)
    )
    assert any("posts on one bad reading" in problem for problem in problems)
