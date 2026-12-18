"""The runner that scores the fan-out reviewer on the code-review eval set, on scratch repos."""

import json

from dev.reviewer_eval import (
    Case,
    Expected,
    Review,
    Totals,
    checkout,
    report,
    reviewer_argv,
)
from lib.git_testing import commit, git_out, init_repo, scrub_process_git_env

SECRETS_RULE = '---\npaths:\n  - "secrets/**"\n---\n\nThe secrets rule.\n'


def _bug(name: str, findings: int = 1) -> Case:
    expected = tuple(Expected("a.py", 1, f"defect {i}") for i in range(findings))
    return Case(name, "b" * 40, "h" * 40, expected)


def _control(name: str) -> Case:
    return Case(name, "b" * 40, "h" * 40, ())


def test_the_checkout_cannot_reach_the_commit_that_later_fixed_the_case(
    tmp_path, monkeypatch
):
    scrub_process_git_env(monkeypatch)
    repo = init_repo(tmp_path / "repo")
    base = commit(repo, "base", **{"a.py": "x = 1\n"})
    head = commit(repo, "bug", **{"a.py": "x = 2\n"})
    fix = commit(repo, "fix", **{"a.py": "x = 1\n"})
    tree = checkout(Case("pr-1", base, head, ()), tmp_path / "trees", source=repo)

    assert git_out(tree, "rev-parse", "HEAD") == head
    reachable = git_out(tree, "log", "--all", "--format=%H").split()
    assert base in reachable
    assert fix not in reachable


def test_the_reviewer_gets_the_batch_flags_and_the_base_trees_instructions(
    tmp_path, monkeypatch
):
    scrub_process_git_env(monkeypatch)
    repo = init_repo(tmp_path / "repo")
    base = commit(
        repo,
        "base",
        **{"CLAUDE.md": "old instructions\n", ".claude/rules/secrets.md": SECRETS_RULE},
    )
    head = commit(
        repo, "change", **{"CLAUDE.md": "new instructions\n", "secrets/x.yml": "k: v\n"}
    )

    argv = reviewer_argv(repo, Case("pr-1", base, head, ()))

    prompt = argv[argv.index("--append-system-prompt") + 1]
    assert "old instructions" in prompt
    assert "new instructions" not in prompt
    assert "The secrets rule." in prompt
    assert argv[argv.index("--model") + 1] == "opus"
    assert argv[argv.index("--effort") + 1] == "medium"
    assert argv[argv.index("--max-budget-usd") + 1] == "15"
    assert argv[argv.index("--disallowedTools") + 1] == "Edit,Write,NotebookEdit"
    assert "findings" in json.loads(argv[argv.index("--json-schema") + 1])["properties"]


def test_a_finding_counts_as_caught_only_when_an_actionable_match_holds_in_half_its_reviews():
    totals = Totals()
    totals.add(
        _bug("pr-1", findings=3),
        [Review(caught={0, 1}, nit={2}), Review(caught={0}, nit={1}), Review(nit={2})],
    )

    assert (totals.expected, totals.caught, totals.nit) == (3, 1, 2)


def test_a_test_case_is_reported_only_in_totals():
    cases = [_bug("pr-1"), _control("pr-2"), _bug("pr-3"), _control("pr-4")]
    flagged = {"severity": "high", "confidence": 0.9}
    results = {
        "pr-1": [Review()],
        "pr-2": [Review(findings=[flagged])],
        "pr-3": [Review(caught={0})],
        "pr-4": [Review(findings=[flagged, {"severity": "low", "confidence": 0.9}])],
    }

    lines = report(cases, results, frozenset({"pr-1", "pr-2"}))

    text = "\n".join(lines)
    assert "pr-3" not in text and "pr-4" not in text
    test_part = text.split("Test cases")[1]
    assert "1 of 1 findings caught" in test_part
    assert (
        "2.0 findings per review of a healthy PR, 1.0 of them actionable" in test_part
    )
    assert "Tuning cases with a finding never caught: pr-1" in text
