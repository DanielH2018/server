"""The nightly sweep workflow and the pytest-tools action, as census rows.

`test_census_rows_workflows.py` runs `PYTEST_SWEEP_ROWS`. Each row's red half is the real file
with one property broken.
"""

from collections.abc import Callable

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

RUN_STEP = "Run the whole test suite"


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


def sweep_job(change: Callable[[dict], object]) -> Callable[[Workflow], object]:
    return lambda wf: change(jobs(wf)["sweep"])


def _rename_sweep_step(old: str, new: str) -> Callable[[Workflow], object]:
    return sweep_job(
        lambda job: [s.update(name=new) for s in steps(job) if s.get("name") == old]
    )


def _run_in_fixed_order(job: dict) -> None:
    suite = next(s for s in steps(job) if s.get("name") == RUN_STEP)
    suite["run"] = suite["run"].replace("uv pip install pytest-randomly\n", "")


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
)
