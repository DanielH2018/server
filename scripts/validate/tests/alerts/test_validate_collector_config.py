"""`scripts/validate/alert_rules.py`'s collector check, with the tools faked.

The real `otelcol-contrib validate` runs in CI's `alert_rules.py --prove-red` step, against
`good-collector.yaml` and `bad-collector.yaml` under `fixtures/alert_rules/`.

Run: uv run pytest scripts/validate/tests/alerts/test_validate_collector_config.py
"""

from validate import alert_rules


def test_the_render_carries_the_collector_config_is_clean():
    found = alert_rules.rendered_files()
    assert "config.yaml" in alert_rules.FLOOR
    assert "pipelines:" in found["config.yaml"]
    assert alert_rules.floor_problems(found) == []


def test_the_rendered_collector_config_gets_its_validate_check(tmp_path):
    config = tmp_path / "config.yaml"
    checks = alert_rules.tool_checks(
        {"config.yaml": config}, tmp_path, tmp_path, tmp_path
    )
    assert ["otelcol-contrib", "validate", "--config", str(config)] in checks


def test_the_collector_rejecting_its_rendered_config_is_flagged():
    problems = alert_rules.check_tree(
        run=lambda argv: (
            (1, "resource_to_telemetry_conversion is disabled")
            if argv[0] == "otelcol-contrib"
            else (0, "")
        )
    )
    collector = [p for p in problems if "otelcol-contrib validate --config" in p]
    assert len(collector) == 1, problems
    assert "resource_to_telemetry_conversion is disabled" in collector[0]
