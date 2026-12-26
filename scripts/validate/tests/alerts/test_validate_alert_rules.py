"""`scripts/validate/alert_rules.py`'s Python phase, with the tools faked.

The pytest shards install no promtool, amtool, pint, lokitool, alloy or otelcol-contrib, so
every tool call here goes through a fake runner. What the tools themselves reject is proven by CI's `alert_rules.py
--prove-red` step, which runs the real binaries against the fixtures under
`fixtures/alert_rules/`.

Run: uv run pytest scripts/validate/tests/alerts/test_validate_alert_rules.py
"""

import re
from pathlib import Path

import pytest

from lib import yaml_fast
from lib.json_types import as_object

from lib.repo_paths import REPO
from validate import alert_conventions, notification_renders, alert_rules


def _tools_pass(argv: list[str]) -> tuple[int, str]:
    """A runner under which every tool passes and each notification render prints its
    expected text."""
    if argv[:3] == ["amtool", "template", "render"]:
        for check, expected in notification_renders.render_checks():
            if check == argv:
                return 0, expected.read_text()
    return 0, ""


def _proof_runner(bad_code: int, bad_output: str, good_code: int = 0):
    """A runner that answers each proof's good fixture with `good_code` and its bad one with
    `bad_code` and `bad_output`."""

    def run(argv: list[str]) -> tuple[int, str]:
        if any(argv[-1].endswith(p.bad) for p in alert_rules.PROOFS):
            return bad_code, bad_output
        return good_code, ""

    return run


def test_the_render_produces_every_floor_file_is_clean():
    found = alert_rules.rendered_files()
    # Non-vacuity: the floor names concrete files, so an emptied FLOOR fails here.
    assert {"prometheus.yml", "alertmanager.yml", "homelab.tmpl"} <= alert_rules.FLOOR
    assert "scrape_configs:" in found["prometheus.yml"]
    assert "receivers:" in found["alertmanager.yml"]
    assert 'define "homelab.title"' in found["homelab.tmpl"]
    assert alert_rules.floor_problems(found) == []


def test_a_render_missing_a_floor_file_is_flagged():
    problems = alert_rules.floor_problems({"prometheus.yml": "scrape_configs: []\n"})
    assert any("alertmanager.yml" in p for p in problems), problems
    assert not any("prometheus.yml" in p for p in problems), problems


def test_every_discovered_input_gets_its_tool_check(tmp_path):
    rules = tmp_path / "rules"
    tests = tmp_path / "tests"
    loki_rules = tmp_path / "loki-rules"
    rules.mkdir()
    tests.mkdir()
    loki_rules.mkdir()
    (rules / "meta.yaml").write_text("groups: []\n")
    (tests / "meta.test.yaml").write_text("tests: []\n")
    (loki_rules / "logs.yaml").write_text("groups: []\n")
    config = tmp_path / "prometheus.yml"
    am_config = tmp_path / "alertmanager.yml"

    checks = alert_rules.tool_checks(
        {"prometheus.yml": config, "alertmanager.yml": am_config},
        rules,
        tests,
        loki_rules,
    )

    assert checks == [
        ["amtool", "check-config", str(am_config)],
        ["promtool", "check", "config", "--syntax-only", str(config)],
        ["promtool", "check", "rules", str(rules / "meta.yaml")],
        ["promtool", "test", "rules", str(tests / "meta.test.yaml")],
        ["pint", *alert_rules.PINT_ARGS, str(rules)],
        ["lokitool", "rules", "lint", "--dry-run", str(loki_rules / "logs.yaml")],
    ]


def test_the_tree_with_tools_that_pass_is_clean():
    assert alert_rules.check_tree(run=_tools_pass) == []


def test_a_tool_rejecting_the_rendered_config_is_flagged():
    problems = alert_rules.check_tree(run=lambda argv: (1, "FAILED: bad field"))
    config = [p for p in problems if "check config --syntax-only" in p]
    assert len(config) == 1, problems
    assert "FAILED: bad field" in config[0]


def test_a_lokitool_rejection_of_a_loki_rule_file_is_flagged():
    # fact: k8s/roles/loki-homelab/CLAUDE.md#A new rule file joins `loki_homelab_rule_groups` in the same commit, and every rules edit restarts Loki
    problems = alert_rules.check_tree(
        run=lambda argv: (
            (1, "could not parse expression")
            if argv[0] == "lokitool"
            else _tools_pass(argv)
        )
    )
    assert len(problems) == 1, problems
    assert "lokitool rules lint --dry-run" in problems[0], problems
    assert (
        problems[0].split("`")[1].endswith("loki-homelab/files/rules/homelab-logs.yaml")
    )


def test_alloy_rejecting_the_rendered_config_is_flagged():
    """Alloy's match-stage parser refusing a selector Loki accepts."""
    problems = alert_rules.check_tree(
        run=lambda argv: (
            (1, "unsupported stage in selector")
            if argv[:2] == ["alloy", "run"]
            else _tools_pass(argv)
        )
    )
    assert len(problems) == 1, problems
    assert "alloy run" in problems[0], problems
    assert "unsupported stage in selector" in problems[0], problems


def test_a_rejected_alertmanager_config_is_flagged():
    problems = alert_rules.check_tree(
        run=lambda argv: (
            (1, "undefined receiver")
            if argv[:2] == ["amtool", "check-config"]
            else _tools_pass(argv)
        )
    )
    assert len(problems) == 1, problems
    assert "amtool check-config" in problems[0] and "undefined receiver" in problems[0]


def _alertmanager_render() -> tuple[str, str, str]:
    """The real Secret template's text, its rendered `alertmanager.yml` and `homelab.tmpl`."""
    found = alert_rules.rendered_files()
    return (
        alert_rules.ALERTMANAGER_SOURCE.read_text(),
        found["alertmanager.yml"],
        found["homelab.tmpl"],
    )


def test_go_templates_that_survive_the_render_are_clean():
    source, rendered, templates = _alertmanager_render()
    # Non-vacuity: named members of both inputs, so a renamed template or emptied raw block fails
    # here.
    assert '{{ template "homelab.title" . }}' in alert_rules.RAW_BLOCK.findall(source)
    assert set(alert_rules.TEMPLATE_DEFINE.findall(templates)) == {
        "homelab.mention",
        "homelab.title",
        "homelab.message",
        "homelab.email",
        "homelab.check",
        "homelab.karma",
    }
    assert alert_rules.go_template_problems(source, rendered, templates) == []


def test_a_parseable_go_expression_the_render_consumed_is_flagged():
    """The case amtool cannot see. The message reference is rewritten outside its raw block
    in a form Jinja parses, so the source no longer holds it and the render drops it. The
    `define` in homelab.tmpl still requires it."""
    source, rendered, templates = _alertmanager_render()
    reference = "'{% raw %}{{ template \"homelab.message\" . }}{% endraw %}'"
    assert source.count(reference) == 1, "the fixture edit no longer matches the source"
    edited = source.replace(reference, "'{{ template_message | default(\"\") }}'")
    consumed = rendered.replace('{{ template "homelab.message" . }}', "")
    problems = alert_rules.go_template_problems(edited, consumed, templates)
    assert len(problems) == 1 and 'template "homelab.message"' in problems[0], problems


def test_a_raw_block_the_render_lost_is_flagged():
    source, rendered, templates = _alertmanager_render()
    consumed = rendered.replace(alert_rules.WATCHDOG_STATUS, "")
    problems = alert_rules.go_template_problems(source, consumed, templates)
    assert any(alert_rules.WATCHDOG_STATUS in p for p in problems), problems


def test_tools_that_accept_good_and_reject_bad_fixtures_are_clean():
    markers = "\n".join(p.marker for p in alert_rules.PROOFS)
    assert alert_rules.prove_red(run=_proof_runner(1, markers)) == []


def test_a_tool_that_accepts_its_bad_fixture_is_flagged():
    problems = alert_rules.prove_red(run=_proof_runner(0, ""))
    assert len(problems) == len(alert_rules.PROOFS), problems
    assert all("which it must reject" in p for p in problems), problems


def test_a_tool_that_never_ran_is_flagged():
    """A missing binary also exits non-zero. Read as a rejection, it would pass the proof."""
    problems = alert_rules.prove_red(
        run=_proof_runner(127, "No such file or directory", good_code=127)
    )
    assert len(problems) == 2 * len(alert_rules.PROOFS), problems
    assert any("which it must accept" in p for p in problems), problems
    assert any("without saying" in p for p in problems), problems


def test_every_proof_names_fixtures_that_exist():
    """Non-vacuity: one proof per tool command, each with both fixtures committed."""
    commands = {(p.tool, *p.args) for p in alert_rules.PROOFS}
    assert commands == {
        ("promtool", "check", "rules"),
        ("promtool", "test", "rules"),
        ("amtool", "check-config"),
        ("promtool", "check", "config", "--syntax-only"),
        ("pint", *alert_rules.PINT_ARGS),
        ("lokitool", "rules", "lint", "--dry-run"),
        ("alloy", "run"),
        ("otelcol-contrib", "validate", "--config"),
    }
    # promtool test rules has two proofs; the second shows condition 3 of the third `service` source
    # rests on promtool.
    assert [p.bad for p in alert_rules.PROOFS if p.args == ("test", "rules")] == [
        "bad-rules.test.yaml",
        "bad-job-service-rules.test.yaml",
    ]
    for proof in alert_rules.PROOFS:
        assert (alert_rules.FIXTURES / proof.good).is_file(), proof.good
        assert (alert_rules.FIXTURES / proof.bad).is_file(), proof.bad


def test_ci_provisions_the_tools_then_runs_the_red_proof():
    """The red proof exists only as this CI step; dropping it leaves the tools unproven."""
    workflow = (REPO / ".github" / "workflows" / "ci.yml").read_text()
    provision = workflow.find("run: scripts/validate/alert_tools.sh\n")
    prove = workflow.find(
        "run: uv run python scripts/validate/alert_rules.py --prove-red\n"
    )
    hooks = workflow.find("- name: Run hooks")
    assert -1 < provision < prove < hooks, (provision, prove, hooks)
    assert re.search(
        r'entry = "uv run --frozen python scripts/validate/alert_rules\.py --skip-passed"',
        (REPO / "prek.toml").read_text(),
    )


def test_the_tree_rules_meet_every_convention_is_clean():
    groups, keys = alert_rules.rendered_rule_keys()
    # Non-vacuity: the floor and the list name the group, and the file holds its alerts.
    assert "alerting-meta" in alert_conventions.GROUP_FLOOR
    assert groups == [
        "alerting-meta",
        "workload-service",
        "k8s-workloads",
        "k8s-services",
        "loki-homelab",
        "flux",
        "ingress-probes",
        "host-checks",
        "expected-checks",
        "deploy-pipeline",
        "gate-jobs",
        "registry",
        "bridge-exporter",
        "container-checks",
        "scrape-targets",
        "log-pipeline",
        "edge",
        "storage",
        "hosts",
        "smart",
        "extra-probes",
        "pod-producers",
        "pods",
        "k3s-upgrade",
        "arr-apps",
    ]
    assert keys == {
        "alerting-meta.yaml",
        "workload-service.yaml",
        "k8s-workloads.yaml",
        "k8s-services.yaml",
        "loki-homelab.yaml",
        "flux.yaml",
        "ingress-probes.yaml",
        "host-checks.yaml",
        "expected-checks.yaml",
        "deploy-pipeline.yaml",
        "gate-jobs.yaml",
        "registry.yaml",
        "bridge-exporter.yaml",
        "container-checks.yaml",
        "scrape-targets.yaml",
        "log-pipeline.yaml",
        "edge.yaml",
        "storage.yaml",
        "hosts.yaml",
        "smart.yaml",
        "extra-probes.yaml",
        "pod-producers.yaml",
        "pods.yaml",
        "k3s-upgrade.yaml",
        "arr-apps.yaml",
    }
    meta = alert_rules.RULES_DIR / "alerting-meta.yaml"
    doc: dict = as_object(yaml_fast.safe_load(meta.read_text()), meta.name)
    assert {rule["alert"] for rule in doc["groups"][0]["rules"]} >= {
        "Watchdog",
        "PrometheusRuleReloadFailed",
        "AlertmanagerNotificationsFailing",
        "AlertmanagerNotificationsRateLimited",
        "AlertmanagerMetricsMissing",
        "PrometheusRuleEvaluationFailures",
        "WarningUnresolved",
    }
    # The ingress-probes rules take `service` from their scrape job, so the conventions read the
    # rendered prometheus.yml.
    prometheus_yml = alert_rules.rendered_files()["prometheus.yml"]
    assert alert_rules.rule_problems(groups, keys, prometheus_yml=prometheus_yml) == []


def test_a_loki_rule_file_the_list_does_not_name_is_flagged(tmp_path):
    # fact: k8s/roles/loki-homelab/CLAUDE.md#A new rule file joins `loki_homelab_rule_groups` in the same commit, and every rules edit restarts Loki
    for stem in ("homelab-logs", "stray"):
        (tmp_path / f"{stem}.yaml").write_text("groups: []\n")

    problems = alert_rules.check_tree(
        run=_tools_pass,
        render_loki_rules=lambda: (["homelab-logs"], {"homelab-logs.yaml"}),
        loki_rules_dir=tmp_path,
    )

    assert problems == [
        "loki-homelab/files/rules/stray.yaml: loki_homelab_rule_groups does not name it, "
        "so it never reaches the loki-homelab-rules ConfigMap. Add the group to the list."
    ]


@pytest.mark.parametrize("every_rule", [False, True])
def test_the_rule_tests_read_whole_rule_files_only_with_every_rule(every_rule):
    whole = []

    def run(argv: list[str]) -> tuple[int, str]:
        if argv[-1].endswith("host-checks.part0.test.yaml"):
            doc: dict = as_object(yaml_fast.safe_load(Path(argv[-1]).read_text()), "")
            whole.append(
                doc["rule_files"] == [str(alert_rules.RULES_DIR / "host-checks.yaml")]
            )
        return _tools_pass(argv)

    assert alert_rules.check_tree(run=run, every_rule=every_rule) == []
    assert whole == [every_rule]
