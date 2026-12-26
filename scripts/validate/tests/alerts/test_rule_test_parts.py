"""How a promtool rule-test file is split into parts that run in parallel.

No promtool runs here. Each test parses the parts with PyYAML, which also refuses an alias whose
anchor is in another part, so a split promtool would reject fails here first.

Run: uv run pytest scripts/validate/tests/alerts/test_rule_test_parts.py
"""

from pathlib import Path

import pytest

from lib import yaml_fast
from lib.json_types import as_object

from validate.alert_conventions import RULE_TESTS_DIR
from validate.validate_lib.rule_test_parts import (
    RuleFile,
    observable_rules,
    split_rule_test,
)

RULES = """\
# The file's own comment.
groups:
  - name: things
    interval: 30s
    rules:
      - alert: Alert0
        expr: up == 0
      # Why Alert1 exists.
      - alert: Alert1
        expr: |
          job:up:sum
            < 1
      - record: job:up:sum
        expr: sum by (job) (up)
      - alert: Alert2
        expr: down > 0
"""


def _groups(eval_times: list[str], anchors: dict[int, str] | None = None) -> str:
    """A rule-test file with one group per eval time; `anchors` maps an index to an extra line."""
    anchors = anchors or {}
    text = "rule_files:\n  - rules.yaml\nevaluation_interval: 1m\ntests:\n"
    for i, eval_time in enumerate(eval_times):
        text += (
            f"  # group {i}\n"
            "  - interval: 1m\n"
            "    input_series: []\n"
            "    alert_rule_test:\n"
            f"      - eval_time: {eval_time}\n"
            f"        alertname: Alert{i}\n"
            f"{anchors.get(i, '')}"
        )
    return text


def _write(tmp_path: Path, text: str, rules: str = RULES) -> Path:
    source = tmp_path / "src" / "thing.test.yaml"
    source.parent.mkdir()
    source.write_text(text)
    (source.parent / "rules.yaml").write_text(rules)
    (tmp_path / "out").mkdir()
    return source


def _rule_file(path: Path) -> RuleFile:
    file = RuleFile.read(path)
    assert file is not None, path
    return file


def _names(part: Path) -> set[str]:
    """The alert and record names of the rules one part evaluates."""
    doc: dict = as_object(yaml_fast.safe_load(part.read_text()), part.name)
    return {
        str(rule.get("alert") or rule["record"])
        for path in doc["rule_files"]
        for rule in _rule_file(Path(path)).rules
    }


def test_a_split_of_the_largest_test_file_runs_every_group_once_is_clean(tmp_path):
    source = RULE_TESTS_DIR / "host-checks.test.yaml"
    original: dict = as_object(yaml_fast.safe_load(source.read_text()), source.name)

    parts = split_rule_test(source, 4, tmp_path)

    seen = []
    for path, indices in parts:
        doc: dict = as_object(yaml_fast.safe_load(path.read_text()), path.name)
        assert doc["evaluation_interval"] == original["evaluation_interval"]
        assert doc["tests"] == [original["tests"][i] for i in indices]
        checked = {
            check["alertname"]
            for group in doc["tests"]
            for check in group["alert_rule_test"]
        }
        assert checked <= _names(path), path.name
        seen += indices
    assert sorted(seen) == list(range(len(original["tests"])))


def test_a_file_whose_groups_the_text_does_not_show_runs_whole(tmp_path):
    source = _write(tmp_path, _groups(["1h", "1h"]) + "group_eval_order: []\n")

    assert split_rule_test(source, 4, tmp_path / "out") == [(source, [0, 1])]
    assert not any((tmp_path / "out").iterdir())


@pytest.mark.parametrize(
    "group,expected",
    [
        ({"alert_rule_test": [{"alertname": "Direct"}]}, {0}),
        ({"alert_rule_test": [{"alertname": "Chained"}]}, {1, 2, 3}),
        ({"promql_expr_test": [{"expr": "sum(b:x:y) > 0"}]}, {2, 3}),
        ({"alert_rule_test": [{"alertname": "ReadsAlerts"}]}, {0, 1, 2, 3, 4}),
        ({"alert_rule_test": [{"alertname": "Unknown"}]}, {0, 1, 2, 3, 4}),
    ],
)
def test_a_group_observes_its_alerts_and_the_recordings_they_read(group, expected):
    rules = [
        {"alert": "Direct", "expr": "up == 0"},
        {
            "alert": "Chained",
            "expr": "up > 0",
            "annotations": {"summary": '{{ query "b:x:y" }}'},
        },
        {"record": "b:x:y", "expr": "rate(\n  a:x:y[5m]\n)"},
        {"record": "a:x:y", "expr": "up"},
        {"alert": "ReadsAlerts", "expr": 'ALERTS{alertname=~".+"}'},
    ]

    assert observable_rules(group, rules) == expected


def test_a_rule_that_does_not_open_with_its_name_leaves_the_file_whole(tmp_path):
    path = tmp_path / "rules.yaml"
    path.write_text(
        RULES.replace(
            "- alert: Alert2\n        expr: down > 0",
            "- expr: down > 0\n        alert: Alert2",
        )
    )

    file = _rule_file(path)

    assert len(file.rules) == 4
    assert file.cut(frozenset({0})) == file.text
