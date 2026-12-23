"""repo_guards runs every listed guard, and it proposes only a stale guard no hook pins.

Run: uv run pytest scripts/dev/tests/ci/test_repo_guards.py
"""

import subprocess

import pytest
from dev import repo_guards
from dev.repo_guards import GUARDS
from lib.repo_paths import REPO
from lib.static_test_hooks import static_test_hooks


def test_every_guard_exists_and_the_list_covers_every_hook_file():
    """A renamed guard or a widened hook turns this red instead of the list going stale (#5077)."""
    hooks = repo_guards.hook_files()
    assert "tests/repo/ratchets/test_allowlist_ratchets.py" in hooks
    missing = [
        p for p in repo_guards.GUARDS if not (REPO / p.split("::", 1)[0]).exists()
    ]
    assert missing == []
    uncovered = [
        f for f in hooks if not any(f.startswith(p) for p in repo_guards.GUARDS)
    ]
    assert uncovered == []


def test_the_guards_run_every_test_of_every_hook_a_batch_skips():
    """A daniel-server batch skips these hooks, so a test only a hook runs would run in CI alone."""
    hooks = static_test_hooks(REPO)
    assert "static-ratchet-tests-python" in hooks
    for hook, entry in hooks.items():
        named = [word for word in entry.split() if "/" in word]
        assert named, hook
        for test in named:
            assert any(test == g or repo_guards.covers(g, test) for g in GUARDS), test


def test_the_validator_red_proof_census_runs_before_a_pr_opens():
    """It fails a PR whose new validator's suite is misnamed, on the PR's own head."""
    census = (
        "scripts/validate/tests/repo_checks/test_every_validator_has_a_red_proof.py"
    )
    assert any(repo_guards.covers(g, census) for g in repo_guards.GUARDS)


def test_a_new_ratchet_hook_file_becomes_a_guard_unless_a_listed_directory_holds_it(
    tmp_path,
):
    (tmp_path / "prek.toml").write_text(
        '[[repos]]\nrepo = "local"\n[[repos.hooks]]\nid = "static-ratchet-tests-new"\n'
        'entry = "uv run pytest -q scripts/new/tests/test_new.py '
        'tests/repo/test_held.py"\n'
        '[[repos.hooks]]\nid = "other"\nentry = "uv run pytest scripts/x/test_other.py"\n'
    )
    guards = repo_guards.guards(tmp_path)
    assert "scripts/new/tests/test_new.py" in guards
    assert "tests/repo/test_held.py" not in guards
    assert "scripts/x/test_other.py" not in guards
    assert guards[: len(repo_guards.LISTED)] == repo_guards.LISTED


def fake_run(
    pytest=0, gate=0, pyright=0, merge_base=0, changed="scripts/a.py\n", calls=None
):
    """A `run` that answers each step of `run_guards` with the given exit code.

    `changed` is what `git diff --name-only` prints for the branch's Python files.
    """

    def run(argv, **kwargs):
        if calls is not None:
            calls.append((argv, kwargs))
        if argv[:2] == ["git", "merge-base"]:
            return subprocess.CompletedProcess(argv, merge_base, "abc123\n", "")
        if argv[:2] == ["git", "diff"]:
            return subprocess.CompletedProcess(argv, 0, changed, "")
        code = (
            pytest
            if "pytest" in argv
            else gate
            if any(a.endswith("render_diff_gates.py") for a in argv)
            else pyright
        )
        return subprocess.CompletedProcess(argv, code)

    return run


@pytest.mark.parametrize("code", [0, 1])
def test_a_run_names_every_guard_and_returns_pytests_exit_code(code):
    calls = []
    assert (
        repo_guards.run_guards(fake_run(pytest=code, calls=calls), lambda: "") == code
    )
    argv, kwargs = calls[0]
    assert argv[1:3] == ["-m", "pytest"]
    assert set(repo_guards.GUARDS) <= set(argv)
    assert kwargs["cwd"] == REPO


def test_the_ci_checks_judge_the_branch_from_its_merge_base():
    calls = []
    assert repo_guards.run_guards(fake_run(calls=calls), lambda: "") == 0
    argvs = [argv for argv, _ in calls]
    assert ["git", "merge-base", "origin/master", "HEAD"] in argvs
    gate = next(a for a in argvs if a[1].endswith("render_diff_gates.py"))
    assert gate[2:] == ["--base", "abc123"]
    diff = next(a for a in argvs if a[:2] == ["git", "diff"])
    assert "abc123" in diff and diff[-2:] == ["--", "*.py"]


def test_pyright_reads_only_the_python_files_the_branch_changed():
    calls = []
    changed = "scripts/a.py\nscripts/b.py\n"
    assert (
        repo_guards.run_guards(fake_run(changed=changed, calls=calls), lambda: "") == 0
    )
    (pyright,) = [argv for argv, _ in calls if "pyright" in argv]
    assert pyright[-2:] == ["scripts/a.py", "scripts/b.py"]
    assert pyright[1:3] == ["scripts/dev/run_slot.py", "--"]


def test_a_branch_that_changed_no_python_runs_no_pyright():
    calls = []
    assert repo_guards.run_guards(fake_run(changed="", calls=calls), lambda: "") == 0
    assert not [argv for argv, _ in calls if "pyright" in argv]


@pytest.mark.parametrize(
    ("step", "line"),
    [
        ({"gate": 1}, "render-diff gate failed (exit 1)"),
        ({"gate": 2}, "render-diff gate failed (exit 2)"),
        ({"pyright": 1}, "pyright failed (exit 1)"),
        (
            {"merge_base": 128},
            "CI checks not run: no merge base with origin/master; is it fetched?",
        ),
    ],
)
def test_a_failed_ci_check_is_flagged_while_the_guards_pass(step, line, capsys):
    assert repo_guards.run_guards(fake_run(**step), lambda: "") == 1
    assert capsys.readouterr().out == f"{line}\n"


def test_the_guards_code_wins_over_a_passing_ci_check():
    assert repo_guards.run_guards(fake_run(pytest=2), lambda: "") == 2


def test_the_advice_follows_the_guards_and_changes_no_exit_code(capsys):
    assert (
        repo_guards.run_guards(fake_run(), lambda: "facts notice: 1 to re-read.") == 0
    )
    assert capsys.readouterr().out == "facts notice: 1 to re-read.\n"


def test_advice_that_cannot_run_says_why_in_one_line_per_source(tmp_path):
    assert repo_guards.advice(tmp_path).splitlines() == [
        "facts notice skipped: no merge base with origin/master; is it fetched?",
        "removed names skipped: no merge base with origin/master; is it fetched?",
        "retired names skipped: CalledProcessError: Command ['git', 'ls-files', '-z', '--', "
        "'*.retirements.yml'] returned non-zero exit status 128.",
        "branch adds skipped: no merge base with origin/master; is it fetched?",
    ]

    def crash(repo):
        raise KeyError("boom")

    sources = (("facts notice", crash), ("removed names", lambda repo: ""))
    assert repo_guards.advice(tmp_path, sources) == (
        "facts notice skipped: KeyError: 'boom'"
    )


def test_a_drop_candidate_holds_no_failing_module_and_no_hook_file():
    guards = ["quiet_test.py", "failing_tests", "node_test.py::test_x", "hook_tests"]
    hooks = ["hook_tests/test_ratchet.py"]
    failing = {"failing_tests/test_one.py", "node_test.py", "failing_tests_other.py"}
    assert repo_guards.drop_candidates(guards, hooks, failing) == ["quiet_test.py"]


def test_drop_candidates_prints_the_quiet_guard_and_runs_nothing(capsys):
    def run(argv, **kwargs):
        pytest.fail(f"ran {argv}")

    windows = []

    def survey(since, until, branch):
        windows.append((until - since).days)
        return {"failing_test.py"}, 0

    guards = ["quiet_test.py", "failing_test.py"]
    assert repo_guards.main(["--drop-candidates"], guards, run, survey) == 0
    out = capsys.readouterr().out
    assert "quiet_test.py: no CI failure since" in out
    assert "failing_test.py" not in out
    assert windows == [7 * repo_guards.DEFAULT_WEEKS]


def test_drop_candidates_fails_when_the_survey_cannot_reach_github(capsys):
    def survey(since, until, branch):
        raise subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 401")

    assert (
        repo_guards.main(["--drop-candidates"], ["quiet_test.py"], survey=survey) == 1
    )
    captured = capsys.readouterr()
    assert "HTTP 401" in captured.err
    assert captured.out == ""


def test_drop_candidates_warns_when_a_red_attempt_had_no_readable_log(capsys):
    def survey(since, until, branch):
        return set(), 2

    assert (
        repo_guards.main(["--drop-candidates"], ["quiet_test.py"], survey=survey) == 0
    )
    out = capsys.readouterr().out
    assert "2 red attempts since" in out
    assert "had no readable log" in out
    assert "quiet_test.py: no CI failure since" in out


def test_only_a_file_citing_an_issue_or_a_date_is_a_cited_candidate(tmp_path):
    checks = tmp_path / "tests" / "repo"
    checks.mkdir(parents=True)
    (checks / "test_issue.py").write_text('"""Guards the #1620 outage."""\n')
    (checks / "test_dated.py").write_text("# The 2026-11-18 audit found it.\n")
    (checks / "test_plain.py").write_text('"""Holds every unit to a level."""\n')
    (checks / "_helper.py").write_text("# #4508\n")
    assert repo_guards.citing_checks(tmp_path) == {
        "tests/repo/test_dated.py": ["2026-11-18"],
        "tests/repo/test_issue.py": ["#1620"],
    }
