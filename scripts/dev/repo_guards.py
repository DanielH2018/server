#!/usr/bin/env python3
"""Run the tests a branch can turn red, once before opening a PR.

Each red in CI costs a full round trip.
A fan-out brief and a hand-run session both call this script, so the list has one home.

    uv run python scripts/dev/repo_guards.py                    # takes one to three minutes
    uv run python scripts/dev/repo_guards.py --drop-candidates  # what the list could lose
    uv run python scripts/dev/repo_guards.py --drop-candidates --cited  # what tests/ could lose

It runs the guards the branch can affect, by the affected-tests table a PR's CI run selects its
modules from (`pytest_shard.affected`), so a guard left out here is left out there. With no table
to fetch, it runs every guard.

It also runs every other module CI selects that takes at most `QUICK_SECONDS` on a runner, and
prints how many slower ones only CI runs. A fan-out batch runs the guards alone, because what a
batch's local tests hold in memory limits how many batches a host fits.

Beside the guards, two CI checks run over the whole branch. The render-diff gate judges it from
its merge base with origin/master, so an object a role stops rendering needs a
`Removes-Object:` trailer before the PR opens. `type_check.py` checks the Python the branch can
affect, because a clean `git merge` runs no commit hook and can bring in an error no commit made.

Then the run prints advice for the branch: each instruction-file section that
cites code the branch changed and whose prose it left unchanged, each name the branch
removed that a doc or a comment still uses, a count of what the branch adds with each
new name that nothing outside tests calls and each new function that takes or returns a raw
dict, and the references left to what each multi-PR migration's retirement manifest retires
(`lib/facts/retirements.py`). Advice changes no exit code.

The whole suite is out of scope. It costs about five times this set, and the operator ruled it
out for fan-out batches (`.claude/hooks/block-batch-full-suite.py`).

`--drop-candidates` reads the CI failure survey (`ci_failures.py`) over the window, so it needs
`gh` and the sandbox off. With `--cited` it lists, in place of the guards, each check file under
`tests/` whose text cites an issue (`#1234`) or a date (`2026-11-18`) and that no red attempt on
master named. A red attempt on a PR branch does not count there. Either list proposes and
deletes nothing: a check that never fails can still be load-bearing, so the operator decides
which go. GitHub keeps an Actions log for 90 days by default, so a longer window reads most red
attempts as unreadable.

Exit codes: pytest's own when running the guards, or 1 when the guards pass and a CI check
fails or finds no merge base; from `--drop-candidates`, 0 the proposal
printed and 1 a `gh` call failed; and 64 for bad arguments.
"""

import re
import subprocess
import sys
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from dev import ci_failures, module_weights, pytest_shard
from dev.affected_lib.table import Selection
from lib import suite_tables
from lib.branch_adds import added_advice
from lib.cli_help import ArgumentParser
from lib.exit_codes import FAILED, OK
from lib.facts.lint import vanished_advice
from lib.facts.notice import branch_notice
from lib.facts.retirements import retirement_advice
from lib.repo_paths import REPO
from lib.static_test_hooks import static_test_hooks

# A higher limit finds little more: up to 3 s held every failing test of 47 of 68 red session runs
# and added 33 s to a mean run, and up to 5 s held those of 55 and added 53 s.
QUICK_SECONDS = 3.0
BATCH_BRIEF = Path(".fanout") / "brief.md"

DEFAULT_WEEKS = 8
CITED_BRANCH = "master"
CITATION = re.compile(r"(?<![\w/&])#\d{2,}\b|\b20\d\d-\d\d-\d\d\b")


def hook_files(repo: Path = REPO) -> list[str]:
    """The test files and nodes the `static-ratchet-tests*` prek hooks run at commit time."""
    words = (
        word for entry in static_test_hooks(repo).values() for word in entry.split()
    )
    return [word for word in words if word.split("::", 1)[0].endswith(".py")]


def covers(guard: str, module: str) -> bool:
    """Whether a failing test module falls under the guard's file, node or directory."""
    path = guard.split("::", 1)[0].rstrip("/")
    return module == path or module.startswith(f"{path}/")


# The guards no hook runs; `guards()` adds every hook file a listed directory does not hold.
LISTED = (
    # The first set.
    "tests/repo",
    "scripts/docs/tests",
    "scripts/lib/tests/script_census/test_entry_points_answer_help.py",
    "scripts/lib/tests/script_census/test_script_classify_package_imports.py",
    "scripts/validate/tests/pins",
    "scripts/validate/tests/renders/test_render_shell.py",
    "hosts/lib/tests/k3s/test_k3s_restart_window.py",
    "scripts/renderer/tests/manifests/test_renderer_task_inputs.py",
    "scripts/deploy_tools/tests/land/test_land_imports.py",
    "scripts/tests/test_mkdocs_config.py",
    "scripts/tests/test_renovate_cosign_release.py",
    "scripts/tests/test_renovate_flux_cli.py",
    "scripts/validate/tests/renders/test_validate_render_templates.py::test_every_path_the_hook_matches_selects_a_family",
    "scripts/validate/tests/renders/test_validate_render_templates.py::test_the_hook_matches_every_path_a_family_selects",
    "scripts/validate/tests/repo_checks/test_every_validator_has_a_red_proof.py",
    "tests/services/alertmanager/test_alertmanager_routing.py",
    "tests/services/alert_rules/test_alert_runbook_urls.py",
    "scripts/validate/tests/host_cases/test_secrets_case.py",
    "scripts/lib/tests/script_census/test_cli_registry.py",
    "scripts/tests/test_renovate_dockerfiles.py",
)


def guards(repo: Path = REPO) -> tuple[str, ...]:
    """`LISTED` plus each file the ratchet hooks run that no listed directory holds."""
    hooks = [f for f in hook_files(repo) if not any(covers(g, f) for g in LISTED)]
    return LISTED + tuple(dict.fromkeys(hooks))


# `--drop-candidates` asks the CI failure survey which of these failed within its window.
GUARDS = guards()


def drop_candidates(
    guards: Iterable[str], hooks: list[str], failing: set[str]
) -> list[str]:
    """The guards that hold none of the `failing` test modules.

    A guard that holds a hook's file stays. A hook file passes at commit, so CI rarely reports
    it, and a daniel-server fan-out batch skips the hook, so this list is its last run before
    the PR. `test_repo_guards.py` requires the list to cover every hook file.
    """
    return [
        guard
        for guard in guards
        if not any(covers(guard, module) for module in failing)
        and not any(hook.startswith(guard) for hook in hooks)
    ]


def citing_checks(repo: Path = REPO) -> dict[str, list[str]]:
    """Map each check file under `tests/` that cites an issue or a date to what it cites."""
    found: dict[str, list[str]] = {}
    for path in sorted((repo / "tests").rglob("test_*.py")):
        cited = list(dict.fromkeys(CITATION.findall(path.read_text())))
        if cited:
            found[path.relative_to(repo).as_posix()] = cited
    return found


Run = Callable[..., subprocess.CompletedProcess]

NOTICE_REF = "origin/master"
NO_BASE = f"CI checks not run: no merge base with {NOTICE_REF}; is it fetched?"

Source = Callable[[Path], str | None]


def _reread(repo: Path) -> str | None:
    return branch_notice(repo, NOTICE_REF, fmt="reread")


def _removed_names(repo: Path) -> str | None:
    return vanished_advice(repo, NOTICE_REF)


def _branch_adds(repo: Path) -> str | None:
    return added_advice(repo, NOTICE_REF)


ADVICE: tuple[tuple[str, Source], ...] = (
    ("facts notice", _reread),
    ("removed names", _removed_names),
    ("retired names", retirement_advice),
    ("branch adds", _branch_adds),
)


def advice(repo: Path = REPO, sources: tuple[tuple[str, Source], ...] = ADVICE) -> str:
    """The lines of every source of ``sources``, or one line saying why a source gave none.

    A source returns its lines, an empty string when it has nothing to say, or None when the
    branch has no merge base with ``NOTICE_REF``.
    """
    blocks = []
    for name, source in sources:
        try:
            text = source(repo)
        except Exception as exc:  # advice never fails the run, so its crash is one line
            text = f"{name} skipped: {type(exc).__name__}: {exc}"
        if text is None:
            text = f"{name} skipped: no merge base with {NOTICE_REF}; is it fetched?"
        if text:
            blocks.append(text)
    return "\n".join(blocks)


def ci_checks(base: str) -> tuple[tuple[str, list[str]], ...]:
    """Each CI check a branch must pass, as its name and argv, judged from ``base``."""
    gate = [sys.executable, "scripts/validate/render_diff_gates.py", "--base", base]
    types = [sys.executable, "scripts/dev/type_check.py", "--since", base]
    return (("render-diff gate", gate), ("pyright", types))


def run_ci_checks(base: str, run: Run = subprocess.run) -> tuple[list[str], list[str]]:
    """Run every CI check from ``base``: what they printed, then one line per failure."""
    printed, failed = [], []
    for name, argv in ci_checks(base):
        done = run(argv, cwd=REPO, check=False, capture_output=True, text=True)
        printed.append(done.stdout or "")
        if done.returncode:
            printed.append(done.stderr or "")
            failed.append(f"{name} failed (exit {done.returncode})")
    return [text.rstrip() for text in printed if text.strip()], failed


def quick_modules(modules: Iterable[str], repo: Path = REPO) -> frozenset[str]:
    """The ``modules`` that take at most ``QUICK_SECONDS`` on a CI runner.

    None in a fan-out batch, and none in a checkout with no weights table.
    """
    weights = module_weights.load(suite_tables.weights_path(repo))
    if not weights or (repo / BATCH_BRIEF).is_file():
        return frozenset()
    seconds = module_weights.packing_seconds(modules, weights)
    return frozenset(m for m, cost in seconds.items() if cost <= QUICK_SECONDS)


def affected_guards(
    selection: Selection, quick: frozenset[str] = frozenset()
) -> tuple[str, ...]:
    """The guards that hold a module of ``selection``, then its ``quick`` modules.

    A listed directory gives its selected modules, and a file or a node gives itself.
    """
    if selection.full:
        return GUARDS
    kept: list[str] = []
    for guard in GUARDS:
        if guard.split("::", 1)[0] in quick:
            continue  # the whole module runs below
        if (REPO / guard).is_dir():
            kept += [module for module in selection.modules if covers(guard, module)]
        elif guard.split("::", 1)[0] in selection.modules:
            kept.append(guard)
    return (*kept, *(m for m in selection.modules if m in quick and m not in kept))


def left_to_ci(selection: Selection, guards: Iterable[str]) -> str:
    """One line that counts the modules CI selects and ``guards`` does not hold."""
    here = {guard.split("::", 1)[0] for guard in guards}
    left = [module for module in selection.modules if module not in here]
    return f"{len(left)} of {len(selection.modules)} selected modules run only in CI"


def _select(base: str) -> Selection:
    """What the diff from ``base`` can affect, by the newest table stored from master."""
    print(suite_tables.fetch())
    selection = pytest_shard.affected(base)
    print(selection.reason, flush=True)
    return selection


def run_guards(
    run: Run = subprocess.run,
    advice: Callable[[], str] = advice,
    select: Callable[[str], Selection] = _select,
    quick: Callable[[Iterable[str]], frozenset[str]] = quick_modules,
) -> int:
    """Run the affected guards beside the CI checks, and return the first failure's code.

    The lines of ``advice`` follow and never change the exit code.
    """
    found = run(
        ["git", "merge-base", NOTICE_REF, "HEAD"],
        cwd=REPO,
        check=False,
        capture_output=True,
        text=True,
    )
    base = found.stdout.strip() if found.returncode == 0 else None
    guards = GUARDS
    if base:
        selection = select(base)
        guards = affected_guards(selection, quick(selection.modules))
        if not selection.full:
            print(left_to_ci(selection, guards), flush=True)
    pytest = [sys.executable, "-m", "pytest", "-q", "-n", "auto", *guards]
    with ThreadPoolExecutor(1) as pool:
        checks = pool.submit(run_ci_checks, base, run) if base else None
        code = run(pytest, cwd=REPO, check=False).returncode if guards else OK
        printed, failed = checks.result() if checks else ([], [NO_BASE])
    for line in [*printed, *failed]:
        print(line)
    text = advice()
    if text:
        print(text)
    return code or (FAILED if failed else OK)


Survey = Callable[[date, date, str | None], tuple[set[str], int]]


def main(
    argv: list[str] | None = None,
    guards: Iterable[str] = GUARDS,
    run: Run = subprocess.run,
    survey: Survey = ci_failures.failing_test_modules,
) -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "--drop-candidates",
        action="store_true",
        help="print the guards with no CI failure in --weeks weeks, run nothing",
    )
    parser.add_argument(
        "--weeks",
        type=int,
        default=DEFAULT_WEEKS,
        help=f"the window for --drop-candidates (default {DEFAULT_WEEKS})",
    )
    parser.add_argument(
        "--cited",
        action="store_true",
        help="with --drop-candidates, list the tests/ files that cite an issue or a date"
        f" and have no {CITED_BRANCH} failure, in place of the guards",
    )
    args = parser.parse_args(argv)
    if args.cited and not args.drop_candidates:
        parser.error("--cited needs --drop-candidates")
    if not args.drop_candidates:
        return run_guards(run)
    today = datetime.now(UTC).date()
    since = today - timedelta(weeks=args.weeks)
    branch = CITED_BRANCH if args.cited else None
    try:
        failing, unread = survey(since, today, branch)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"gh failed: {exc.stderr or exc}", file=sys.stderr)
        return FAILED
    if unread:
        print(
            f"{unread} red attempts since {since} had no readable log, so a file "
            "named below may have failed in one of them"
        )
    if args.cited:
        cited = citing_checks()
        quiet = {path: refs for path, refs in cited.items() if path not in failing}
        print(
            f"{len(quiet)} of {len(cited)} check files that cite an issue or a date have"
            f" no {CITED_BRANCH} failure since {since}; the operator decides which go"
        )
        for path, refs in quiet.items():
            print(f"{path}  {', '.join(refs)}")
        return OK
    candidates = drop_candidates(guards, hook_files(), failing)
    for path in candidates:
        print(f"{path}: no CI failure since {since}")
    if not candidates:
        print(f"every guard failed in CI since {since}, or a hook runs it")
    return OK


if __name__ == "__main__":
    sys.exit(main())
