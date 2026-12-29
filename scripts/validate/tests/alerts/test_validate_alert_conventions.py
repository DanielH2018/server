"""`scripts/validate/alert_conventions.py`: the rule conventions promtool does not check.

Most flagged cases copy the real alerting-meta rule file and its test into a temporary tree,
then edit one thing, so each sits one change away from the clean copy.

Run: uv run pytest scripts/validate/tests/alerts/test_validate_alert_conventions.py
"""

import pytest
import yaml

from lib import yaml_fast
from lib.host_alerts import HOST_SERVICE

from validate import alert_conventions


def _rule_tree(tmp_path, edit_rules=None, edit_tests=None):
    """The real alerting-meta rule file and its test, copied under `tmp_path`, each passed
    through an optional edit of its parsed form first.

    Returns:
        The rule directory and the test directory.
    """
    rules_dir = tmp_path / "files" / "rules"
    tests_dir = tmp_path / "tests" / "rules"
    rules_dir.mkdir(parents=True)
    tests_dir.mkdir(parents=True)
    rules = yaml_fast.safe_load(
        (alert_conventions.RULES_DIR / "alerting-meta.yaml").read_text()
    )
    tests = yaml_fast.safe_load(
        (alert_conventions.RULE_TESTS_DIR / "alerting-meta.test.yaml").read_text()
    )
    if edit_rules:
        edit_rules(rules)
    if edit_tests:
        edit_tests(tests)
    (rules_dir / "alerting-meta.yaml").write_text(yaml.safe_dump(rules))
    (tests_dir / "alerting-meta.test.yaml").write_text(yaml.safe_dump(tests))
    for part in alert_conventions.RULE_TESTS_DIR.glob("alerting-meta.*.test.yaml"):
        (tests_dir / part.name).write_text(part.read_text())
    return rules_dir, tests_dir


def _meta_rules(doc):
    return doc["groups"][0]["rules"]


def _reload_rule(doc):
    """The PrometheusRuleReloadFailed rule, the one ordinary alert the flagged cases edit."""
    (rule,) = [
        r for r in _meta_rules(doc) if r.get("alert") == "PrometheusRuleReloadFailed"
    ]
    return rule


def _rule_problems(rules_dir, tests_dir, groups=("alerting-meta",)):
    return alert_conventions.rule_problems(
        list(groups),
        {f"{g}.yaml" for g in groups},
        rules_dir,
        tests_dir,
        templates_file=rules_dir / "absent.tmpl",
    )


def test_an_empty_rule_directory_is_flagged(tmp_path):
    rules_dir = tmp_path / "rules"
    tests_dir = tmp_path / "tests"
    rules_dir.mkdir()
    tests_dir.mkdir()
    problems = alert_conventions.rule_problems([], set(), rules_dir, tests_dir)
    assert any("no files/rules/alerting-meta.yaml" in p for p in problems), problems


def test_a_rule_file_the_list_does_not_name_is_flagged(tmp_path):
    rules_dir, tests_dir = _rule_tree(tmp_path)
    problems = _rule_problems(rules_dir, tests_dir, groups=())
    assert any("observability_rule_groups does not name it" in p for p in problems), (
        problems
    )


def test_a_rendered_configmap_missing_a_listed_group_is_flagged(tmp_path):
    rules_dir, tests_dir = _rule_tree(tmp_path)
    problems = alert_conventions.rule_problems(
        ["alerting-meta"], set(), rules_dir, tests_dir, rules_dir / "absent.tmpl"
    )
    assert any(
        "ConfigMap and observability_rule_groups disagree" in p for p in problems
    )


def test_an_alert_with_no_test_is_flagged(tmp_path):
    def drop_reload_cases(tests):
        for case in tests["tests"]:
            case["alert_rule_test"] = [
                c
                for c in case["alert_rule_test"]
                if c["alertname"] != "PrometheusRuleReloadFailed"
            ]

    problems = _rule_problems(*_rule_tree(tmp_path, edit_tests=drop_reload_cases))
    assert problems == [
        "alerting-meta/PrometheusRuleReloadFailed: no test case fires it"
    ]


@pytest.mark.parametrize(
    "changes",
    [
        {"expr": "prometheus_config_last_reload_successful == 1"},
        {"for": "20m"},
        {"keep_firing_for": "5m"},
        {"labels": {"severity": "critical"}},
    ],
    ids=["expr", "for", "keep_firing_for", "severity"],
)
def test_an_untested_copy_that_differs_from_the_tested_rule_is_flagged(
    tmp_path, changes
):
    def add_a_copy_for_loki(rules):
        rule = _reload_rule(rules)
        labels = {**rule["labels"], "service": "loki", **changes.get("labels", {})}
        _meta_rules(rules).append({**rule, **changes, "labels": labels})

    problems = _rule_problems(*_rule_tree(tmp_path, edit_rules=add_a_copy_for_loki))
    assert len(problems) == 1, problems
    assert problems[0].startswith(
        "alerting-meta/PrometheusRuleReloadFailed for service loki: no firing case"
    )


def _host_rule(host, origin):
    return {
        "alert": "HostDown",
        "expr": f'up{{job="node", origin="{origin}"}} == 0',
        "labels": {"severity": "warning", "service": host},
    }


def test_a_per_host_copy_is_flagged_only_when_its_origin_names_another_host():
    tested = _host_rule("daniel-box", "daniel-box")
    asserted = {("HostDown", "daniel-box", "warning")}
    twin = _host_rule("daniel-server", "daniel-server")
    stray = _host_rule("daniel-server", "daniel-box")
    assert alert_conventions.unasserted_rules([tested, twin], asserted) == []
    assert alert_conventions.unasserted_rules([tested, stray], asserted) == [stray]


def test_a_rule_that_takes_service_from_its_join_needs_a_case_of_its_own_severity():
    rule = {"alert": "Joined", "expr": "up == 0", "labels": {"severity": "critical"}}
    unasserted = alert_conventions.unasserted_rules
    assert unasserted([rule], {("Joined", "loki", "critical")}) == []
    assert unasserted([rule], {("Joined", "loki", "warning")}) == [rule]


def test_a_rule_that_names_its_host_needs_a_case_asserting_some_host():
    rule = _host_rule(HOST_SERVICE, "daniel-box")
    unasserted = alert_conventions.unasserted_rules
    assert unasserted([rule], {("HostDown", "daniel-box", "warning")}) == []
    assert unasserted([rule], {("HostDown", "", "warning")}) == [rule]
    assert unasserted([rule], {("HostDown", "daniel-box", "critical")}) == [rule]


def test_a_group_stepping_weeks_at_one_minute_is_flagged(tmp_path):
    def stretch_first_group(tests):
        tests["tests"][0]["alert_rule_test"][-1]["eval_time"] = "2000h"

    problems = _rule_problems(*_rule_tree(tmp_path, edit_tests=stretch_first_group))
    assert len(problems) == 1, problems
    assert problems[0].startswith(
        "tests/rules/alerting-meta.test.yaml: test group 1 evaluates"
    ), problems
    assert "over the cap of 250000 evaluations" in problems[0]


@pytest.mark.parametrize(
    "labels,expected",
    [
        ({"severity": "page", "service": "observability"}, "severity is 'page'"),
        ({"service": "observability"}, "severity is None"),
        ({"severity": "warning"}, "carries no service label"),
        (
            {"severity": "warning", "service": "observability", "shadow": "yes"},
            "shadow is 'yes'",
        ),
    ],
)
def test_an_alert_with_a_label_outside_the_conventions_is_flagged(
    tmp_path, labels, expected
):
    def relabel(rules):
        _reload_rule(rules)["labels"] = labels

    problems = _rule_problems(*_rule_tree(tmp_path, edit_rules=relabel))
    assert any(expected in p for p in problems), problems


def test_a_mapping_join_with_no_unmapped_fallback_is_flagged(tmp_path):
    def take_service_from_a_join(rules):
        rule = _reload_rule(rules)
        rule["expr"] = (
            "(kube_deployment_status_replicas_unavailable > 0) * on(namespace, deployment) "
            "group_left(service) homelab:deployment_service:info"
        )
        del rule["labels"]["service"]

    problems = _rule_problems(
        *_rule_tree(tmp_path, edit_rules=take_service_from_a_join)
    )
    assert any('no service="unmapped" fallback' in p for p in problems), problems


def test_a_placeholder_in_a_rule_file_or_the_alertmanager_template_is_flagged(tmp_path):
    def substitute(rules):
        _reload_rule(rules)["annotations"]["summary"] = "Reload failed on ${host}."

    rules_dir, tests_dir = _rule_tree(tmp_path, edit_rules=substitute)
    templates = tmp_path / "files" / "alertmanager" / "homelab.tmpl"
    templates.parent.mkdir(parents=True)
    templates.write_text('{{ define "homelab.title" }}${title}{{ end }}\n')
    problems = alert_conventions.rule_problems(
        ["alerting-meta"], {"alerting-meta.yaml"}, rules_dir, tests_dir, templates
    )
    assert {p.split(": holds `${`")[0] for p in problems} == {
        "files/rules/alerting-meta.yaml",
        "files/alertmanager/homelab.tmpl",
    }


def test_a_test_file_with_no_zero_series_case_is_flagged(tmp_path):
    def feed_every_case(tests):
        for case in tests["tests"]:
            if not case["input_series"]:
                case["input_series"] = [{"series": "up", "values": "1"}]

    problems = _rule_problems(*_rule_tree(tmp_path, edit_tests=feed_every_case))
    assert any("no case with empty input_series" in p for p in problems), problems


def test_a_zero_series_case_that_fires_only_the_watchdog_is_flagged():
    """The Watchdog fires on any input, so an empty-input case firing it proves nothing."""
    watchdog = _watchdog()
    check = {
        "alertname": "Watchdog",
        "exp_alerts": [{"exp_labels": watchdog["labels"]}],
    }
    tests = {"tests": [{"input_series": [], "alert_rule_test": [check]}]}
    [problem] = alert_conventions.rule_test_problems("meta", [watchdog], tests)
    assert "no case with empty input_series fires an alert other than" in problem


def _fires_on_nothing(alert, series=()):
    check = {"alertname": alert, "exp_alerts": [{"exp_labels": {}}]}
    return {"tests": [{"input_series": list(series), "alert_rule_test": [check]}]}


_COVER = {"covered": ("covering", "Gone")}


def test_a_cover_row_whose_alert_fires_on_no_input_is_clean():
    tests = {"covered": {"tests": []}, "covering": _fires_on_nothing("Gone")}
    assert alert_conventions.zero_series_cover_problems(tests, _COVER) == []


def test_a_cover_row_whose_alert_needs_input_is_flagged():
    tests = {"covered": {"tests": []}, "covering": _fires_on_nothing("Gone", [{}])}
    [problem] = alert_conventions.zero_series_cover_problems(tests, _COVER)
    assert "nothing covers covered" in problem


def test_a_cover_row_its_own_file_does_not_need_is_flagged():
    tests = {
        "covered": _fires_on_nothing("Own"),
        "covering": _fires_on_nothing("Gone"),
    }
    [problem] = alert_conventions.zero_series_cover_problems(tests, _COVER)
    assert "delete its ZERO_SERIES_COVER row" in problem


def test_every_cover_row_names_a_rule_file():
    stems = {p.stem for p in alert_conventions.RULES_DIR.glob("*.yaml")}
    assert alert_conventions.ZERO_SERIES_COVER.keys() <= stems


def test_a_rule_file_with_no_test_file_is_flagged(tmp_path):
    rules_dir, tests_dir = _rule_tree(tmp_path)
    for test_file in tests_dir.glob("alerting-meta*.test.yaml"):
        test_file.unlink()
    problems = _rule_problems(rules_dir, tests_dir)
    assert problems == [
        "files/rules/alerting-meta.yaml holds alerts and "
        "tests/rules/alerting-meta.test.yaml does not exist"
    ]


def _watchdog(expr="vector(1)"):
    return {
        "alert": "Watchdog",
        "expr": expr,
        "labels": {"severity": "info", "service": "observability"},
    }


def _doc(group, rule):
    return {"groups": [{"name": group, "rules": [rule]}]}


@pytest.mark.parametrize(
    "rules,expected",
    [
        pytest.param(
            {"alerting-meta": {"alert": "Other"}},
            "no rule is named Watchdog",
            id="none",
        ),
        pytest.param(
            {"alerting-meta": _watchdog(), "flux": _watchdog()},
            "2 rules are named Watchdog",
            id="a-second-one",
        ),
        pytest.param(
            {"alerting-meta": _watchdog(expr="up == 0")},
            "'vector(1)'",
            id="another-expression",
        ),
    ],
)
def test_anything_but_one_always_firing_watchdog_is_flagged(rules, expected):
    docs = {group: _doc(group, rule) for group, rule in rules.items()}
    [problem] = alert_conventions.watchdog_problems(docs)
    assert expected in problem


@pytest.mark.parametrize(
    "expr",
    [
        "vector(1)",
        "time() > 0",
        "scalar(vector(1)) and on() vector(0)",
        'label_replace(vector(1), "dst", "$1", "src", "(.*)")',
        "1e3 > 2",
    ],
)
def test_a_constant_expression_is_flagged(expr):
    rule = {**_watchdog(expr), "alert": "AlwaysOn"}
    [problem] = alert_conventions.rule_file_problems("meta", _doc("meta", rule))
    assert "names no metric, so the alert fires forever" in problem
