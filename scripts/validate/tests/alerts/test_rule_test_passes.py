"""`alert_rules.check_tree` skips a rule-test file that passed until one of its inputs changes."""

from pathlib import Path

import pytest

from validate import alert_rules


class Tree:
    """Two rule files with one two-group test each, and a runner that records what it ran.

    Attributes:
        tested: The rule-test files the last `check` ran at least one part of, by stem.
        others: How many other tool calls the last `check` made.
        version: The exit code and output of `promtool --version`.
        part_result: Called with a part's file name for its exit code and output.
    """

    def __init__(self, root: Path) -> None:
        self.rules = root / "rules"
        self.tests = root / "tests"
        self.rules.mkdir(parents=True)
        self.tests.mkdir()
        for name in ("a", "b"):
            (self.rules / f"{name}.yaml").write_text(f"groups: [{{name: {name}}}]\n")
            (self.tests / f"{name}.test.yaml").write_text(
                f"rule_files:\n  - ../rules/{name}.yaml\n"
                "tests:\n" + "  - alert_rule_test: [{eval_time: 1m}]\n" * 2
            )
        self.tested: set[str] = set()
        self.others = 0
        self.version = (0, "promtool, version 3.0.0")
        self.part_result = lambda _part: (0, "")

    def run(self, argv: list[str]) -> tuple[int, str]:
        if argv == ["promtool", "--version"]:
            return self.version
        if argv[:3] == ["promtool", "test", "rules"]:
            part = Path(argv[-1]).name
            self.tested.add(part.split(".")[0])
            return self.part_result(part)
        self.others += 1
        return 0, ""

    def check(self, passes_dir: Path | None) -> set[str]:
        """Run `check_tree` over the tree and return `tested`."""
        self.tested = set()
        self.others = 0
        alert_rules.check_tree(
            run=self.run,
            render=lambda: alert_rules.Renders(
                files=dict.fromkeys(alert_rules.RENDERED, ""),
                rule_keys=set(),
                loki_rule_keys=set(),
                alloy_config="",
            ),
            rules_dir=self.rules,
            tests_dir=self.tests,
            jobs=2,
            passes_dir=passes_dir,
        )
        return self.tested


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    return Tree(tmp_path / "tree")


@pytest.fixture
def store(tmp_path: Path) -> Path:
    return tmp_path / "passes"


def test_a_second_run_skips_the_rule_tests_and_makes_every_other_call(tree, store):
    assert tree.check(store) == {"a", "b"}
    others = tree.others
    assert tree.check(store) == set()
    assert tree.others == others > 0


@pytest.mark.parametrize("changed", ["rules/a.yaml", "tests/a.test.yaml"])
def test_a_changed_file_runs_only_its_own_test(tree, store, changed):
    tree.check(store)
    path = tree.rules.parent / changed
    path.write_text("# changed\n" + path.read_text())
    assert tree.check(store) == {"a"}


def test_a_file_with_one_failed_part_runs_again(tree, store):
    tree.part_result = lambda part: (int(part == "a.part0.test.yaml"), "")
    tree.check(store)
    assert tree.check(store) == {"a"}


def test_only_the_flag_outside_ci_turns_the_store_on():
    on = alert_rules.remembered_passes_dir(True, {})
    assert on is not None and on.name == "alert-rule-passes"
    assert alert_rules.remembered_passes_dir(False, {}) is None
    assert alert_rules.remembered_passes_dir(True, {"CI": "true"}) is None
