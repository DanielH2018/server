"""Guards for eval-run.sh's own worktree and its failure paths.

eval-run grades, tests and commits in its own worktree, never the primary checkout, so a failed
run leaves nothing there for `homelab-checkout-sync` to read as dirty. The next run's
prepare_tree discards whatever the worktree holds, and that is where eval-run differs from
docs-refresh: its staged file is a week of paid API calls, not generator output, so every arm
that leaves the commit unpublished copies it outside the worktree first.

The functions are executed, not pattern-matched. Each is lifted out of the RENDERED template by
name and sourced into a scratch git repository, so what runs is the production code rather than
a copy of its logic. Every behaviour carries the half that proves the test can go red.

`say_failure` is here for the same reason as in docs-refresh.sh: prek keeps going past a
failure and mkdocs-strict is the last hook, so an unfiltered tail of a rejected commit always
ends `...Passed` and names nothing. Its fallback carries more weight here than in docs-refresh —
two of the three call sites pass a log that has never been near a hook.
"""

import re
import subprocess
from pathlib import Path

from _shell_render import rendered_shell_text
from lib.proc_testing import run, write_exec

SCRIPT = rendered_shell_text("components", "eval-sweep", "eval-run.sh.j2")
DOCS_REFRESH = rendered_shell_text("components", "docs-refresh", "docs-refresh.sh.j2")

# Named, not globbed: a rename would otherwise leave every test sourcing an empty string and passing
# on nothing.
SOURCED = (
    "say_failure",
    "keep_failure_log",
    "keep_sweep_output",
    "keep_unpublished_history",
    "within_budget",
)


def _function(name: str) -> str:
    """The body of one shell function, from `name() {` to the closing brace in column one.

    Reads the RENDER, not the .j2 source: a value moved into a role default would leave
    a source-text match looking for `{{ ... }}` matching nothing, and sourcing the render means a
    stray Jinja expression would arrive substituted rather than literal.
    """
    # One-liner form first: a `{.*?^}` pattern tried first would swallow the next multi-line
    # function whole.
    match = re.search(rf"^{name}\(\) \{{[^\n]*\}}$", SCRIPT, re.M) or re.search(
        rf"^{name}\(\) \{{\n.*?^\}}$", SCRIPT, re.M | re.S
    )
    assert match, (
        f"{name}() is gone from eval-run.sh.j2 — this module sources it by name"
    )
    body = match.group(0)
    assert "{{" not in body, (
        f"{name}() gained a Jinja expression; it can no longer be sourced"
    )
    return body


PRELUDE = "\n".join(_function(name) for name in SOURCED)


def _bash(
    script: str, cwd: Path, stamp_dir: Path, prelude: str = PRELUDE
) -> subprocess.CompletedProcess:
    """Run `script` with the production functions in scope.

    GIT_* is stripped from the environment, not merely overridden: `git commit` exports GIT_DIR
    and GIT_INDEX_FILE to its hooks, so a pytest run under prek inherits them and every git
    command here would write the REAL repository whatever `cwd` says.
    """
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(cwd),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "STAMP_DIR": str(stamp_dir),
        "FAILURE_LOG": str(stamp_dir / "failure-20261012T020000Z.log"),
        "FAILURE_LOGS_KEPT": "5",
        "UNPUBLISHED_HISTORY": str(stamp_dir / "unpublished-history.json"),
        "SWEEP_ARCHIVE": str(stamp_dir / "sweeps"),
        "SWEEPS_KEPT": "8",
    }
    return run(
        ["bash", "-uo", "pipefail", "-c", f"{prelude}\n{script}"], cwd=cwd, env=env
    )


def _tree(tmp_path: Path) -> Path:
    """A scratch checkout holding a committed evals/history.json and one other tracked file."""
    repo = tmp_path / "server"
    (repo / "evals").mkdir(parents=True)
    (repo / "evals/history.json").write_text('{"runs": []}\n')
    (repo / "evals/README.md").write_text("prose\n")
    _bash(
        "git init -q -b master . && git add -A && "
        "git -c commit.gpgsign=false commit -qm init --no-verify",
        repo,
        tmp_path / "stamp",
    ).check_returncode()
    return repo


def _stage_a_sweep(repo: Path, stamp: Path) -> None:
    """Append this week's result and stage it, the way the cron does before committing."""
    (repo / "evals/history.json").write_text('{"runs": [{"score": 0.9}]}\n')
    _bash("git add evals/history.json", repo, stamp).check_returncode()


def test_the_keep_copies_the_sweep_outside_the_tree(tmp_path):
    """ACCEPT: the paid result survives the next prepare_tree, at a path the alert names."""
    repo, stamp = _tree(tmp_path), tmp_path / "stamp"
    _stage_a_sweep(repo, stamp)
    run = _bash('keep_unpublished_history; printf %s "$KEPT_NOTE"', repo, stamp)
    assert (
        stamp / "unpublished-history.json"
    ).read_text() == '{"runs": [{"score": 0.9}]}\n'
    assert run.stdout == f"sweep kept at {stamp / 'unpublished-history.json'}"


def test_a_copy_that_failed_is_reported_as_a_lost_sweep(tmp_path):
    """REJECT: the note must not claim a copy that never happened.

    `cp` is silenced, so a $STAMP_DIR that cannot be created (a full disk, wrong ownership)
    would otherwise leave the alert asserting `sweep kept at <path>` with nothing at that path.
    """
    repo, stamp = _tree(tmp_path), tmp_path / "stamp"
    _stage_a_sweep(repo, stamp)
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where the stamp directory should be\n")
    run = _bash(
        f"STAMP_DIR={blocked}; UNPUBLISHED_HISTORY={blocked}/unpublished-history.json; "
        'keep_unpublished_history; printf %s "$KEPT_NOTE"',
        repo,
        stamp,
    )
    assert run.stdout.startswith("SWEEP LOST"), run.stdout


def _code(text: str) -> str:
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def test_every_step_after_the_tree_is_prepared_runs_in_the_tree():
    """The grading, the suite, the commit and the publish all run in $TREE, outside $REPO.

    The primary checkout keeps ignored debris CI never sees, and a filesystem walker in the
    suite reads it as a role git does not have.
    """
    code = _code(SCRIPT)
    tree = next(line for line in code.splitlines() if line.startswith("TREE="))
    assert "$REPO" not in tree and "/server" not in tree, tree
    entered = code.index('cd "$TREE"')
    assert code.index('prepare_tree "$BASE"') < entered
    for step in (
        "publish_pr.py unlanded",
        'for agent_dir in "$TREE"/evals/cases/*/',
        "python -m pytest",
        "git commit -m",
        "publish_pr.py publish",
    ):
        assert entered < code.index(step), f'{step!r} runs before cd "$TREE"'
    assert 'cd "$REPO"' not in code[entered:], (
        "the script returns to the primary checkout"
    )
    assert "$REPO/" not in code[entered:], code[entered:]


def _arm(condition: str) -> str:
    code = _code(SCRIPT)
    branch = code[code.index(f"if {condition}; then") :]
    return branch[: branch.index("\nfi\n")]


def test_every_arm_that_leaves_the_commit_unpublished_keeps_the_sweep():
    """A failed suite, commit or push leaves the sweep only in $TREE, which the next run cleans."""
    for condition in (
        '[ "$SUITE_RC" -ne 0 ]',
        '[ "$COMMIT_RC" -ne 0 ]',
        '[ "$PUB_RC" -eq 1 ]',
    ):
        branch = _arm(condition)
        assert "keep_unpublished_history" in branch, branch
        assert "${KEPT_NOTE}" in branch, branch


def _alert(log_text: str, tmp_path: Path) -> str:
    """The message say_failure would log for a run that wrote `log_text`."""
    log = tmp_path / "commit.log"
    log.write_text(log_text)
    # Single quotes are literal to bash and a pytest tmp_path holds none, so the path needs no other
    # escaping.
    run = _bash(
        f"alert() {{ printf '%s' \"$1\"; }}; say_failure 'commit failed' '{log}'",
        tmp_path,
        tmp_path / "stamp",
    )
    return run.stdout


def test_the_alert_names_the_failing_hook(tmp_path):
    """ACCEPT: prek keeps going past a failure and mkdocs-strict is the last hook.

    The 400-byte tail of the whole run therefore always ends `...Passed`. This log has that
    shape: the failure is early and buried under far more than 400 bytes of later output, so
    a plain tail sees only `Passed` lines.
    """
    log = (
        "Check YAML.........Passed\n"
        "gen-doc-fragments..Failed\n"
        "- hook id: gen-doc-fragments\n"
        "- files were modified by this hook\n"
    ) + "Build the docs site (mkdocs --strict)...............Passed\n" * 20
    alert = _alert(log, tmp_path)
    assert "gen-doc-fragments" in alert, alert
    assert len(alert) <= 500


def test_the_alert_falls_back_to_the_plain_tail_when_no_hook_failed(tmp_path):
    """REJECT: a filter with no fallback returns EMPTY here, which is worse than uninformative.

    This matters more in eval-run than in docs-refresh. Only the commit call site can carry a
    prek token at all: the other two pass the report-merge log and $TREND_OUT, and this is the
    latter — a trend.py crash, the one thing the history-unchanged arm exists to report. The
    script runs without `set -e`, so nothing would notice an empty message.
    """
    log = (
        "Traceback (most recent call last):\n"
        '  File "evals/trend.py", line 91, in record_run\n'
        "KeyError: 'cases'\n"
    )
    # Non-vacuity: the fixture must take the FALLBACK path; `Failed` is unanchored, so a reworded
    # traceback could test the other branch green.
    for token in ("Failed", "- hook id:", "files were modified by this hook"):
        assert token not in log, f"the fallback fixture matches the filter on {token!r}"
    alert = _alert(log, tmp_path)
    assert "KeyError: 'cases'" in alert, alert


def test_neither_cron_tails_the_whole_log_unfiltered():
    """The plain-tail body is the bug; keep it out of both scripts.

    The two crons share the failure-alert shape. A guard on one script only would let the next
    one drift back.
    """
    for name, text in (("eval-run", SCRIPT), ("docs-refresh", DOCS_REFRESH)):
        assert 'say_failure() { alert "$1: $(tr' not in text, (
            f"{name}.sh.j2 tails the whole log again; a prek rejection ends `...Passed`"
        )
        assert "files were modified by this hook" in text, (
            f"{name}.sh.j2 no longer filters for prek's failure tokens"
        )


def _docs_refresh_function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}$", DOCS_REFRESH, re.M | re.S)
    assert match, f"{name}() is gone from docs-refresh.sh.j2"
    return match.group(0)


def test_the_suite_alert_and_failure_log_are_docs_refresh_s_own_code():
    """The copies stay identical, so test_docs_refresh_failure_path.py's behavioural tests cover
    them here too: the summary that names the failing ids, and one log per run."""
    for name in ("suite_summary", "say_suite_failure", "keep_failure_log"):
        assert _function(name) == _docs_refresh_function(name), name
    for text in (SCRIPT, DOCS_REFRESH):
        assert (
            "\nFAILURE_LOG=\"$STAMP_DIR/failure-$(date -u '+%Y%m%dT%H%M%SZ').log\""
            in text
        )


def test_the_suite_failure_branch_pushes_the_summary():
    """REJECT the call site that uses say_failure: its `Failed` token matches pytest's shutdown noise."""
    branch = SCRIPT[SCRIPT.index('if [ "$SUITE_RC" -ne 0 ]; then') :]
    branch = branch[: branch.index("\nfi\n")]
    assert 'say_suite_failure "eval-run: the test suite failed' in branch, branch
    assert "say_failure " not in branch, branch


def test_neither_cron_reads_the_exit_code_through_a_negation():
    """`if ! git commit` makes `$?` the status of the negation, which is always 0.

    Both scripts report git's exit code, because "hook rejection?" is a guess and an alert
    that names no cause leaves the failure undiagnosed.
    """
    for name, text in (("eval-run", SCRIPT), ("docs-refresh", DOCS_REFRESH)):
        # Anchored to a statement: both scripts name the rejected form in a comment, which a bare
        # `in`
        # check would match.
        assert not re.search(r"^\s*if ! git commit", text, re.M), (
            f"{name}.sh.j2 reads git commit's status through a negation; $? is 0 there"
        )
        assert "COMMIT_RC=$?" in text, (
            f"{name}.sh.j2 no longer captures git commit's exit code"
        )
        assert "(git exit ${COMMIT_RC})" in text, (
            f"{name}.sh.j2 captures the exit code but does not report it"
        )


def test_the_state_directory_is_created_outside_the_checkout():
    """The stamp directory is a unit-owned path under /var/lib/homelab, never inside $REPO.

    A file recording a failure that itself parks `homelab-checkout-sync` would be the bug wearing
    the fix's clothes.
    """
    assert 'STAMP_DIR="/var/lib/homelab/eval-run.d"' in SCRIPT


def _sweep(tmp_path: Path, n: int) -> tuple[Path, Path]:
    """A finished sweep's temp output: two agents' --json reports and the console log."""
    reports, log = tmp_path / f"reports{n}", tmp_path / f"console{n}.log"
    reports.mkdir()
    (reports / "deploy.json").write_text(
        f'[{{"case": "c{n}", "reason": "judge said no"}}]\n'
    )
    (reports / "review.json").write_text("[]\n")
    log.write_text(f"FAIL deploy/c{n}: assertion failed\n")
    return reports, log


def _keep(tmp_path: Path, n: int, archive: Path) -> None:
    reports, log = _sweep(tmp_path, n)
    # `date` is pinned per sweep so the archive names are distinct and ordered, as a week apart.
    _bash(
        f"date() {{ printf '20261{n:03d}T020000Z'; }}; "
        f"REPORT_DIR={reports}; LOG={log}; keep_sweep_output",
        tmp_path,
        archive.parent,
    ).check_returncode()


def test_a_sweep_keeps_its_per_run_reports_and_console_log(tmp_path):
    """ACCEPT: the reports and the log naming each failing run survive the temp dirs."""
    stamp = tmp_path / "stamp"
    _keep(tmp_path, 1, stamp / "sweeps")
    (kept,) = (stamp / "sweeps").iterdir()
    assert "judge said no" in (kept / "deploy.json").read_text()
    assert (kept / "review.json").exists()
    assert "FAIL deploy/c1" in (kept / "console.log").read_text()


def test_the_sweep_archive_keeps_only_the_newest_sweeps(tmp_path):
    """REJECT: the oldest sweeps are pruned, so the archive cannot grow without bound."""
    stamp = tmp_path / "stamp"
    for n in range(1, 11):
        _keep(tmp_path, n, stamp / "sweeps")
    kept = sorted(p.name for p in (stamp / "sweeps").iterdir())
    assert len(kept) == 8, kept
    assert kept[0] == "20261003T020000Z", (
        "the two oldest sweeps should be the ones pruned"
    )


def test_the_sweep_is_kept_before_anything_overwrites_its_console_log():
    """The suite and the commit both write `>"$LOG"`, so a keep at exit holds no sweep lines.

    The call must sit after the agent loop and before the first command that truncates $LOG.
    """
    call = SCRIPT.index("\nkeep_sweep_output\n")
    assert SCRIPT.index('--json "$REPORT_DIR/$agent.json"') < call, (
        "keep_sweep_output runs before the sweep has written anything"
    )
    first_truncate = re.search(r'[^>]>"\$LOG"', SCRIPT)
    assert first_truncate and call < first_truncate.start(), (
        "keep_sweep_output runs after $LOG was overwritten; it keeps no sweep output"
    )


def _grade(tmp_path: Path, cost: str) -> subprocess.CompletedProcess:
    """Run the script's own grading loop over agents a, b and c, each costing `cost` dollars.

    The fake engine appends its agent and whether it holds the key to `calls`, and a child of the
    loop's shell then prints whether it does.
    """
    (tmp_path / "reports").mkdir()
    for agent in "abc":
        (tmp_path / "tree/evals/cases" / agent).mkdir(parents=True)
    (tmp_path / "bin").mkdir()
    write_exec(
        tmp_path / "bin/node",
        "#!/bin/bash\n"
        'while [ "$1" != --json ]; do [ "$1" = --agent ] && agent="$2"; shift; done\n'
        f'echo "$agent ${{ANTHROPIC_API_KEY-none}}" >>{tmp_path}/calls\n'
        f'echo \'[{{"_runs": [{{"capUsd": {cost}}}]}}, {{"_runs": []}}]\' >"$2"\n',
    )
    start = SCRIPT.index('FAILED_AGENTS=""\n')
    loop = SCRIPT[start : SCRIPT.index("\nkeep_sweep_output\n", start)]
    budget = re.search(r"^SWEEP_BUDGET_USD=\d+$", SCRIPT, re.M)
    assert budget
    return _bash(
        f"{budget.group(0)}; ANTHROPIC_API_KEY=sentinel; TREE={tmp_path}/tree; "
        f"NODE_BIN={tmp_path}/bin; ENGINE=engine; SKIP_FILE=skip; "
        f"REPORT_DIR={tmp_path}/reports; LOG={tmp_path}/log\n{loop}\n"
        'printf "over=%s " "$OVER_BUDGET"; bash -c \'echo "later=${ANTHROPIC_API_KEY-none}"\'',
        tmp_path,
        tmp_path / "stamp",
    )


def test_only_the_engine_call_is_handed_the_api_key(tmp_path):
    result = _grade(tmp_path, cost="4")
    assert (tmp_path / "calls").read_text() == "a sentinel\nb sentinel\nc sentinel\n"
    assert result.stdout == "over= later=none\n", result.stderr
    assert "export ANTHROPIC_API_KEY" not in SCRIPT
    assert "\nunset CREDENTIALS_DIRECTORY" in SCRIPT


def test_a_sweep_that_reaches_its_budget_starts_no_further_agent(tmp_path):
    result = _grade(tmp_path, cost="13")
    assert (tmp_path / "calls").read_text() == "a sentinel\nb sentinel\n"
    assert result.stdout.startswith("over=c "), result.stderr


def test_a_report_with_no_readable_cost_stops_the_sweep(tmp_path):
    result = _grade(tmp_path, cost="oops")
    assert (tmp_path / "calls").read_text() == "a sentinel\n"
    assert result.stdout.startswith("over=b "), result.stderr


def test_a_sweep_over_budget_or_refused_by_the_tool_check_records_nothing():
    code = _code(SCRIPT)
    first_paid_call = code.index('"$NODE_BIN/node" "$ENGINE"')
    assert code.index("evals/tool_check.py") < first_paid_call
    for condition in ('! TOOL_CHECK="$("$UV" run', '[ -n "$OVER_BUDGET" ]; then'):
        start = code.index(f"if {condition}")
        arm = code[start : code.index("\nfi\n", start)]
        assert start < code.index("git add evals/history.json")
        assert "exit 1" in arm and "PUSH_STATUS=up" not in arm, arm
