"""The nightly sweep workflow and the pytest-tools action, as census rows.

`test_census_rows_workflows.py` runs `PYTEST_SWEEP_ROWS`. Each row's red half is the real file
with one property broken.
"""

import tomllib
from collections.abc import Callable

from _helpers import REPO
from _ci_job_rows import (
    SWEEP,
)
from _row_table import Census, Subject, tracked
from _workflow_rows import (
    Workflow,
    jobs,
    judge,
    mutants,
    runs,
    steps,
    triggers,
)
from ci_verdict import CI_GATE_NAME

PYTEST_TOOLS = ".github/actions/pytest-tools/action.yml"
RUN_STEP = "Run the whole test suite"
CACHE_STEP = "Cache the age and apt-utils binaries"
INSTALL_STEP = "Install age and apt-utils for the tests"
DOTFILES_STEP = "Deploy the dotfiles packages the hooks and the pruner import"
IMAGE_VERSION = "steps.image.outputs.version"


def sweep_step(wf: Workflow, name: str) -> dict | None:
    return next(
        (s for s in steps(jobs(wf).get("sweep", {})) if s.get("name") == name), None
    )


def _sweep_run_problems(wf: Workflow) -> list[str]:
    found = []
    declared = triggers(wf)
    if not declared.get("schedule"):
        found.append("the sweep has no schedule")
    if {"push", "pull_request"} & set(declared):
        found.append("the sweep runs per commit, where ci.yml's selection already runs")
    suite = sweep_step(wf, RUN_STEP)
    if suite is None:
        found.append(f"the sweep job has no {RUN_STEP!r} step")
    elif "--changed-since" in runs(suite) or "pytest_shard" in runs(suite):
        found.append("the sweep hands pytest a selection or a shard")
    elif "pytest-randomly" not in runs(suite):
        found.append("the sweep does not run the suite in random order")
    if suite is not None and "--hypothesis-profile=sweep" not in runs(suite):
        found.append("the sweep replays the ci profile's fixed Hypothesis inputs")
    if not any(
        str(s.get("uses", "")).endswith("/pytest-tools")
        for s in steps(jobs(wf).get("sweep", {}))
    ):
        found.append("the sweep does not install the tools ci.yml's legs install")
    return found


def _sweep_grading_problems(wf: Workflow) -> list[str]:
    group = str((wf.get("concurrency") or {}).get("group", ""))
    found = []
    if "github.workflow" not in group or "github.sha" in group:
        found.append(
            f"concurrency group {group!r} can join ci.yml's group for a commit"
        )
    for job_id, job in jobs(wf).items():
        if job.get("name") == CI_GATE_NAME:
            found.append(f"job {job_id} reports under the name of ci.yml's gate")
        writes = (job.get("permissions") or {}).get("issues") == "write"
        if writes and any("pytest" in runs(s) for s in steps(job)):
            found.append(f"job {job_id} runs the suite with a token that writes issues")
    return found


def _action_step(action: Workflow, name: str) -> dict:
    return next(
        (s for s in steps(action.get("runs") or {}) if s.get("name") == name), {}
    )


def _apt_only_without_working_copies(run: str) -> bool:
    """Whether every apt-get line sits in the `else` of the check that the copies run."""
    in_else, guarded = False, []
    for line in run.splitlines():
        text = line.strip()
        if text.startswith("if cached_apt_tools_run"):
            in_else = False
        elif text == "else":
            in_else = True
        elif text == "fi":
            in_else = False
        elif "apt-get" in text:
            guarded.append(in_else)
    return bool(guarded) and all(guarded)


def _apt_cache_problems(action: Workflow) -> list[str]:
    cache = _action_step(action, CACHE_STEP)
    found = []
    key = str((cache.get("with") or {}).get("key", ""))
    if IMAGE_VERSION not in key:
        found.append("the cache key does not carry the runner image version")
    if "${{ runner.arch }}" not in key:
        found.append("the cache key does not carry the runner's architecture")
    if IMAGE_VERSION not in str(cache.get("if", "")):
        found.append("the cache step runs on a runner that names no image version")
    return found


def _apt_fallback_problems(action: Workflow) -> list[str]:
    run = runs(_action_step(action, INSTALL_STEP))
    if _apt_only_without_working_copies(run):
        return []
    return ["apt-get runs whether or not the cached copies work"]


def _sudo_problems(action: Workflow) -> list[str]:
    return [
        f"step {s.get('name')!r} runs sudo, which a runner pod under `restricted` cannot"
        for s in steps(action.get("runs") or {})
        if "sudo" in runs(s)
    ]


def _dotfiles_pin_problems(action: Workflow) -> list[str]:
    ci = _action_step(action, DOTFILES_STEP)["env"]["DOTFILES_SHA"]
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text())
    checkers = pyproject["tool"]["uv"]["sources"]["claude-worktree"]["rev"]
    if ci == checkers:
        return []
    return [
        f"CI's tests import dotfiles {ci}, and pyright reads claude-worktree from "
        f"{checkers} ([tool.uv.sources] in pyproject.toml)"
    ]


def sweep_job(change: Callable[[dict], object]) -> Callable[[Workflow], object]:
    return lambda wf: change(jobs(wf)["sweep"])


def _rename_sweep_step(old: str, new: str) -> Callable[[Workflow], object]:
    return sweep_job(
        lambda job: [s.update(name=new) for s in steps(job) if s.get("name") == old]
    )


def _run_in_fixed_order(job: dict) -> None:
    suite = next(s for s in steps(job) if s.get("name") == RUN_STEP)
    suite["run"] = suite["run"].replace("--with pytest-randomly ", "")


def _run_on_the_ci_profile(job: dict) -> None:
    suite = next(s for s in steps(job) if s.get("name") == RUN_STEP)
    suite["run"] = suite["run"].replace(" --hypothesis-profile=sweep", "")


def _run_a_selection(job: dict) -> None:
    for step in steps(job):
        if step.get("name") == RUN_STEP:
            step["run"] += (
                "uv run python scripts/dev/pytest_shard.py --changed-since HEAD^1\n"
            )


def _drop_the_tools(job: dict) -> None:
    job["steps"].remove(
        next(s for s in steps(job) if "pytest-tools" in str(s.get("uses")))
    )


def _edit_run(name: str, find: str, replace: str) -> Callable[[Workflow], None]:
    def mutate(action: Workflow) -> None:
        step = _action_step(action, name)
        assert find in step["run"], f"{name!r} no longer holds {find!r}"
        step["run"] = step["run"].replace(find, replace)

    return mutate


def _row(path: str, **row) -> dict:
    return {
        "files": lambda: tracked(path),
        "must_find": frozenset({path}),
        "green": (Subject(path),),
        **row,
    }


PYTEST_SWEEP_ROWS = (
    Census(
        **_row(
            SWEEP,
            name="pytest-sweep-runs-the-whole-suite-nightly",
            reason=(
                "ci.yml's pytest legs run a pull request's selection, so `pytest-sweep.yml` is "
                "the run that finds a module the selection table left out. It runs on a "
                "schedule, never per commit where ci.yml's selection already runs, with no "
                "selection or shard handed to pytest, and with the tools ci.yml's legs install, in random order. "
                "It runs Hypothesis under the `sweep` profile, because the default `ci` "
                "profile draws the same inputs every run and finds nothing new once a property "
                "has passed (`tests/hypothesis_profiles.py`)."
            ),
            offence=judge(_sweep_run_problems),
            red=mutants(
                SWEEP,
                no_schedule=lambda wf: triggers(wf).pop("schedule"),
                a_per_push_run=lambda wf: triggers(wf).update(push=None),
                a_per_pull_request_run=lambda wf: triggers(wf).update(
                    pull_request=None
                ),
                a_sweep_that_runs_a_selection=sweep_job(_run_a_selection),
                a_sweep_in_fixed_order=sweep_job(_run_in_fixed_order),
                a_sweep_on_the_ci_profile=sweep_job(_run_on_the_ci_profile),
                a_sweep_without_the_suite_step=_rename_sweep_step(RUN_STEP, "Run"),
                a_sweep_without_the_tools=sweep_job(_drop_the_tools),
            ),
        )
    ),
    Census(
        **_row(
            SWEEP,
            name="pytest-sweep-result-cannot-grade-a-commit",
            reason=(
                "A red sweep is on whatever SHA is master's head when GitHub starts it, 8 to 10 "
                "hours after the cron time, so it is not that commit's verdict. `ci_verdict` "
                "takes the worst check-run per required name on a commit, so a job under the "
                "name of ci.yml's gate would hold every landing behind a SHA whose own run was "
                "green. A concurrency group that joins ci.yml's for a commit lets the sweep "
                "cancel its run. `issues: write` sits on the report job alone, which runs one "
                "script and no test."
            ),
            offence=judge(_sweep_grading_problems),
            red=mutants(
                SWEEP,
                a_group_keyed_on_the_commit=lambda wf: wf["concurrency"].update(
                    group="${{ github.workflow }}-${{ github.sha }}"
                ),
                a_group_not_keyed_on_the_workflow=lambda wf: wf["concurrency"].update(
                    group="${{ github.ref }}"
                ),
                a_job_under_the_gates_name=sweep_job(
                    lambda job: job.update(name=CI_GATE_NAME)
                ),
                a_suite_job_that_writes_issues=sweep_job(
                    lambda job: job.update(permissions={"issues": "write"})
                ),
            ),
        )
    ),
    Census(
        **_row(
            PYTEST_TOOLS,
            name="pytest-tools-apt-cache-key-carries-the-image-version",
            reason=(
                "A leg copies the binaries apt-get installed into `$RUNNER_TEMP/pinned/apt-tools`, "
                "and a later leg installs those copies instead of running apt-get (#8684). The "
                "copies link against the image's own libraries, so the cache key carries the "
                "image version, and the architecture, because pull requests run on arm64 and the "
                "nightly sweep on x64. A runner that names no image version skips the cache step."
            ),
            offence=judge(_apt_cache_problems),
            red=mutants(
                PYTEST_TOOLS,
                a_key_without_the_image_version=lambda a: _action_step(a, CACHE_STEP)[
                    "with"
                ].update(key="apt-tools-${{ runner.arch }}"),
                a_key_without_the_architecture=lambda a: _action_step(a, CACHE_STEP)[
                    "with"
                ].update(key=f"apt-tools-{IMAGE_VERSION}"),
                a_cache_step_with_no_image_condition=lambda a: _action_step(
                    a, CACHE_STEP
                ).pop("if"),
            ),
        )
    ),
    Census(
        **_row(
            PYTEST_TOOLS,
            name="pytest-tools-apt-get-is-the-fallback-branch",
            reason=(
                "`apt-get` stays as the branch a leg takes when the cached copies are absent or "
                "do not run. An `apt-get` outside that `else` runs on every leg and spends the "
                "install time the cache saves (#8684)."
            ),
            offence=judge(_apt_fallback_problems),
            red=mutants(
                PYTEST_TOOLS,
                an_apt_get_outside_the_fallback=_edit_run(
                    INSTALL_STEP,
                    "if cached_apt_tools_run; then",
                    "if true; then\n  apt-get install -y age",
                ),
            ),
        )
    ),
    Census(
        **_row(
            PYTEST_TOOLS,
            name="pytest-tools-dotfiles-pin-is-the-type-checkers-pin",
            reason=(
                "CI's tests import the dotfiles `claude_worktree` at `DOTFILES_SHA`, and "
                "pyright reads its signatures from the `lint` group's copy at the "
                "`[tool.uv.sources]` rev. Two different commits would type-check against an "
                "interface the tests do not run. Renovate's `DanielH2018/dotfiles` group moves "
                "both literals and `uv.lock` in one PR."
            ),
            offence=judge(_dotfiles_pin_problems),
            red=mutants(
                PYTEST_TOOLS,
                a_dotfiles_sha_the_checkers_do_not_read=lambda a: _action_step(
                    a, DOTFILES_STEP
                )["env"].update(DOTFILES_SHA="0" * 40),
            ),
        )
    ),
    Census(
        **_row(
            PYTEST_TOOLS,
            name="pytest-tools-runs-no-sudo",
            reason=(
                "No step runs `sudo`, so the action runs unchanged in a runner pod with no "
                "root, which `restricted` Pod Security admits (docs/deploy/ci/ci-throughput.md, "
                "'No self-hosted runner and no paid plan')."
            ),
            offence=judge(_sudo_problems),
            red=mutants(
                PYTEST_TOOLS,
                a_sudo_apt_get_update=_edit_run(
                    INSTALL_STEP,
                    'apt-get -q "${private[@]}" update',
                    "sudo apt-get update -q",
                ),
            ),
        )
    ),
)
