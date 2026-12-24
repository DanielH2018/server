"""`alert_rules.check_tree` skips a rule-test file that passed until one of its inputs changes."""

import os
import subprocess
from pathlib import Path

import pytest

from validate import alert_rules
from validate.validate_lib.rule_test_passes import UNUSED_DAYS, RuleTestPasses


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
            render=dict,
            render_rules=lambda: ([], set()),
            render_loki_rules=lambda: ([], set()),
            render_alloy=lambda: "",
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


def test_another_worktree_with_the_same_content_skips_them(tree, store, tmp_path):
    tree.check(store)
    assert Tree(tmp_path / "other").check(store) == set()


def test_without_a_store_every_test_runs_each_time(tree):
    assert tree.check(None) == {"a", "b"}
    assert tree.check(None) == {"a", "b"}


@pytest.mark.parametrize("changed", ["rules/a.yaml", "tests/a.test.yaml"])
def test_a_changed_file_runs_only_its_own_test(tree, store, changed):
    tree.check(store)
    path = tree.rules.parent / changed
    path.write_text("# changed\n" + path.read_text())
    assert tree.check(store) == {"a"}


def test_a_changed_promtool_runs_every_test(tree, store):
    tree.check(store)
    tree.version = (0, "promtool, version 3.0.1")
    assert tree.check(store) == {"a", "b"}


def test_a_changed_splitter_is_not_a_pass(tree, store, tmp_path):
    tree.check(store)
    splitter = tmp_path / "rule_test_parts.py"
    splitter.write_text("# another splitter\n")
    test_file = tree.tests / "a.test.yaml"
    assert RuleTestPasses(store, tree.run).has_passed(test_file)
    assert not RuleTestPasses(store, tree.run, splitter).has_passed(test_file)


def test_an_unknown_promtool_version_remembers_nothing(tree, store):
    tree.version = (1, "no release asset")
    tree.check(store)
    assert tree.check(store) == {"a", "b"}


def test_a_file_with_one_failed_part_runs_again(tree, store):
    tree.part_result = lambda part: (int(part == "a.part0.test.yaml"), "")
    tree.check(store)
    assert tree.check(store) == {"a"}


def test_a_timed_out_file_runs_again(tree, store):
    def time_out(part: str) -> tuple[int, str]:
        if part == "a.part0.test.yaml":
            raise subprocess.TimeoutExpired(part, 600)
        return 0, ""

    tree.part_result = time_out
    with pytest.raises(subprocess.TimeoutExpired):
        tree.check(store)
    tree.part_result = lambda _part: (0, "")
    assert "a" in tree.check(store)


def test_a_rule_file_edited_during_the_run_is_not_remembered(tree, store):
    rule_file = tree.rules / "a.yaml"
    original = rule_file.read_text()

    def edit(_part: str) -> tuple[int, str]:
        rule_file.write_text(original + "# edited\n")
        return 0, ""

    tree.part_result = edit
    tree.check(store)
    rule_file.write_text(original)
    assert tree.check(store) == {"a"}


def test_a_rule_file_glob_always_runs(tree, store):
    path = tree.tests / "a.test.yaml"
    path.write_text(path.read_text().replace("a.yaml", "*.yaml"))
    tree.check(store)
    assert tree.check(store) == {"a"}


def test_a_half_written_entry_is_not_a_pass(tree, store):
    tree.check(store)
    entries = list(store.iterdir())
    assert len(entries) == 2
    for entry in entries:
        entry.write_text(entry.read_text()[:10])
    assert tree.check(store) == {"a", "b"}


def test_a_store_that_cannot_be_written_runs_every_test(tree, store):
    store.write_text("a file where the directory belongs")
    tree.check(store)
    assert tree.check(store) == {"a", "b"}


def test_only_an_entry_unused_past_the_limit_is_deleted(tree, store):
    tree.check(store)
    unused = store / "unused"
    unused.write_text("unused")
    recent = unused.stat().st_mtime - (UNUSED_DAYS - 1) * 86400
    for entry in store.iterdir():
        os.utime(entry, (recent, recent))
    os.utime(unused, (0, 0))

    assert tree.check(store) == set()

    assert not unused.exists()
    # A use renews an entry, so one in daily use never reaches the limit.
    assert all(entry.stat().st_mtime > recent + 3600 for entry in store.iterdir())


def test_only_the_flag_outside_ci_turns_the_store_on():
    on = alert_rules.remembered_passes_dir(True, {})
    assert on is not None and on.name == "alert-rule-passes"
    assert alert_rules.remembered_passes_dir(False, {}) is None
    assert alert_rules.remembered_passes_dir(True, {"CI": "true"}) is None
