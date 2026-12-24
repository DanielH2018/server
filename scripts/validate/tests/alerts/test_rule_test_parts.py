"""How a promtool rule-test file is split into parts that run in parallel.

No promtool runs here. Each test parses the parts with PyYAML, which also refuses an alias whose
anchor is in another part, so a split promtool would reject fails here first.

Run: uv run pytest scripts/validate/tests/alerts/test_rule_test_parts.py
"""

from pathlib import Path

import pytest

from lib import yaml_fast
from lib.json_types import as_object

from validate.alert_conventions import RULE_TESTS_DIR, RULES_DIR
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


def test_groups_sharing_an_anchor_stay_in_one_part_in_source_order(tmp_path):
    anchors = {
        0: "        exp_alerts: &shared\n          - exp_labels: {a: b}\n",
        2: "        exp_alerts: *shared\n",
    }
    source = _write(tmp_path, _groups(["100h", "100h", "100h", "100h"], anchors))

    parts = split_rule_test(source, 4, tmp_path / "out")

    holding = [indices for _path, indices in parts if 0 in indices]
    assert holding == [[0, 2]], parts
    for path, _indices in parts:
        yaml_fast.safe_load(path.read_text())


def test_the_costliest_group_gets_a_part_of_its_own_and_short_groups_share_one(
    tmp_path,
):
    source = _write(tmp_path, _groups(["175h", "1m", "1m"]))

    parts = split_rule_test(source, 2, tmp_path / "out")

    assert sorted(indices for _path, indices in parts) == [[0], [1, 2]]


def test_a_part_evaluates_only_the_rules_its_groups_can_observe(tmp_path):
    source = _write(tmp_path, _groups(["100h", "100h"]))

    parts = split_rule_test(source, 2, tmp_path / "out")

    assert {tuple(indices): _names(path) for path, indices in parts} == {
        (0,): {"Alert0"},
        (1,): {"Alert1", "job:up:sum"},
    }


def test_every_rule_leaves_the_rule_files_whole(tmp_path):
    source = _write(tmp_path, _groups(["100h", "100h"]))

    parts = split_rule_test(source, 2, tmp_path / "out", every_rule=True)

    for path, _indices in parts:
        doc: dict = as_object(yaml_fast.safe_load(path.read_text()), path.name)
        assert doc["rule_files"] == [str(source.parent / "rules.yaml")]


def test_a_file_whose_groups_the_text_does_not_show_runs_whole(tmp_path):
    source = _write(tmp_path, _groups(["1h", "1h"]) + "group_eval_order: []\n")

    assert split_rule_test(source, 4, tmp_path / "out") == [(source, [0, 1])]
    assert not any((tmp_path / "out").iterdir())


def test_a_rule_file_promtool_would_refuse_is_left_for_promtool_to_name(tmp_path):
    source = _write(tmp_path, _groups(["1h", "1h"]), rules="groups: [\n")

    assert split_rule_test(source, 4, tmp_path / "out") == [(source, [0, 1])]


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


def test_a_cut_keeps_the_kept_rules_text(tmp_path):
    path = tmp_path / "rules.yaml"
    path.write_text(RULES)

    cut = _rule_file(path).cut(frozenset({1, 2}))

    assert (
        cut
        == RULES[: RULES.index("      - alert: Alert0")]
        + RULES[
            RULES.index("      - alert: Alert1") : RULES.index("      - alert: Alert2")
        ]
    )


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


def test_every_rule_file_of_the_role_can_be_cut_is_clean(tmp_path):
    files = [_rule_file(path) for path in sorted(RULES_DIR.glob("*.yaml"))]
    several = {file.path.stem: file for file in files if len(file.rules) > 1}
    assert {"host-checks", "pods", "workload-service"} <= several.keys()

    whole = [
        name for name, file in several.items() if file.cut(frozenset({0})) == file.text
    ]

    assert whole == []
