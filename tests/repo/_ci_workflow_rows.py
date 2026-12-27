"""The CI workflow's host-package case jobs and the hand-off action they call, as census rows.

`test_census_rows_workflows.py` runs `CI_ROWS`. Each row's red half is the real file with one
property broken.
"""

import re
from collections.abc import Callable

from _row_table import Census, Subject, tracked
from _workflow_rows import (
    runs,
    CI,
    Workflow,
    jobs,
    judge,
    mutants,
    steps,
)

CASES_ENTRY = "scripts/validate/host_package_cases.py"
BOOTSTRAP_FLAG = "--bootstrap"
LEGS_JOB = "host_packages"
BOOTSTRAP_JOB = "host_packages_bootstrap"
BUILD_JOB = "host_packages_build"
GATE_JOB = "prek"
CASES_STEP = "Run the updater cases in systemd containers"
BUILD_STEP = "Build both renders with the pinned nfpm"
IMAGE_STEP = "Build the test image for this release"
START_STEP = "Start the test image for this release"
# Each cases job, and its steps the job's own gate alone decides.
GATED_STEPS = {
    LEGS_JOB: (START_STEP, IMAGE_STEP, CASES_STEP),
    BOOTSTRAP_JOB: (
        START_STEP,
        IMAGE_STEP,
        "Run the bootstrap cases in systemd containers",
    ),
}
CASES_READ = "steps.render.outputs.cases == 'true'"
RUN_CASES_GATE = "needs.host_packages_build.outputs.run-cases == 'true'"
CASES_VERDICT = re.compile(
    r'cases=\$\(uv run python scripts/validate/host_packages\.py cases-changed "\$base" \\\n'
    r'\s+"\$RUNNER_TEMP/base-tree" --inputs "\$CASE_INPUTS"\)\n'
    r'if \[ "\$EVENT" = push \] && \[ -z "\$GREEN_BASE" \]; then cases=true; fi\n'
    r'echo "cases=\$cases" >> "\$GITHUB_OUTPUT"'
)


def ci_job(wf: Workflow, name: str) -> dict:
    return jobs(wf).get(name, {})


def named_steps(job: dict, name: str) -> list[dict]:
    return [s for s in steps(job) if s.get("name") == name]


def ci_row(**row) -> dict:
    return {
        "files": lambda: tracked(CI),
        "must_find": frozenset({CI}),
        "green": (Subject(CI),),
        **row,
    }


def edit_steps(job: str, find: str, replace: str) -> Callable[[Workflow], None]:
    """A mutation that rewrites `find` in the `run` and `if` of every step of `job`."""

    def mutate(wf: Workflow) -> None:
        for step in steps(wf["jobs"][job]):
            for key in ("run", "if"):
                if find in str(step.get(key, "")):
                    step[key] = step[key].replace(find, replace)

    return mutate


def _bootstrap_job_ids(wf: Workflow) -> list[str]:
    return [
        job_id
        for job_id, job in jobs(wf).items()
        for step in steps(job)
        if CASES_ENTRY in runs(step) and BOOTSTRAP_FLAG in runs(step).split()
    ]


def _releases(job: dict) -> list[str]:
    include = ((job.get("strategy") or {}).get("matrix") or {}).get("include") or []
    return sorted({leg["release"] for leg in include})


def _bootstrap_release_problems(wf: Workflow) -> list[str]:
    legs = _releases(ci_job(wf, LEGS_JOB))
    found = []
    if not legs:
        found.append(f"{LEGS_JOB} runs no release")
    covered = {
        job_id: _releases(ci_job(wf, job_id)) for job_id in _bootstrap_job_ids(wf)
    }
    if covered != {BOOTSTRAP_JOB: legs}:
        found.append(f"the bootstrap jobs cover {covered}, the legs run {legs}")
    return found


def _cases_gate_problems(wf: Workflow) -> list[str]:
    build = ci_job(wf, BUILD_JOB)
    found = []
    renders = [s for s in steps(build) if s.get("id") == "render"]
    if len(renders) != 1 or not CASES_VERDICT.search(runs(renders[0])):
        found.append(
            "the render step does not write cases-changed's verdict to `cases`"
        )
    if CASES_READ not in str((build.get("outputs") or {}).get("run-cases")):
        found.append(f"the {BUILD_JOB} `run-cases` output does not read `cases`")
    for step in named_steps(build, BUILD_STEP):
        if CASES_READ not in str(step.get("if")):
            found.append(f"{BUILD_STEP!r} does not read `cases`")
    for job_id, names in GATED_STEPS.items():
        job = ci_job(wf, job_id)
        if RUN_CASES_GATE not in str(job.get("if")):
            found.append(f"the {job_id} job `if` does not read `run-cases`")
        found += [
            f"{job_id} has no one {name!r} step that the job's `run-cases` gate decides"
            for name in names
            if ["if" in step for step in named_steps(job, name)] != [False]
        ]
    return found


def _no_release_at_all(wf: Workflow) -> None:
    for name in (LEGS_JOB, BOOTSTRAP_JOB):
        wf["jobs"][name]["strategy"]["matrix"]["include"] = []


def _cases_on_another_release(wf: Workflow) -> None:
    for leg in wf["jobs"][BOOTSTRAP_JOB]["strategy"]["matrix"]["include"]:
        leg["release"] = "28.04"


def _drop_bootstrap_cases(wf: Workflow) -> None:
    boot = wf["jobs"][BOOTSTRAP_JOB]
    boot["steps"] = [s for s in boot["steps"] if CASES_ENTRY not in runs(s)]


def _set_if(job: str, name: str, value: str) -> Callable[[Workflow], None]:
    def mutate(wf: Workflow) -> None:
        for step in named_steps(wf["jobs"][job], name):
            step["if"] = value

    return mutate


CI_ROWS = (
    Census(
        **ci_row(
            name="ci-bootstrap-job-covers-every-release-the-legs-run",
            reason=(
                "Running the bootstrap cases on fewer releases than the legs would drop "
                "coverage, which is the operator's call, so the job keeps the legs' matrix. "
                "The legs run at least one release, so the comparison cannot pass on two "
                "empty matrices."
            ),
            offence=judge(_bootstrap_release_problems),
            red=mutants(
                CI,
                the_legs_run_no_release=_no_release_at_all,
                a_bootstrap_job_on_another_release=_cases_on_another_release,
                the_bootstrap_job_without_its_cases=_drop_bootstrap_cases,
            ),
        )
    ),
    Census(
        **ci_row(
            name="ci-cases-gates-read-the-cases-changed-verdict",
            reason=(
                "A PR that changes only the container cases' inputs runs those cases on both "
                "legs and in the bootstrap job. `host_packages.py cases-changed` decides whether the PR changes an input "
                "of the cases, and `scripts/validate/tests/host_cases/test_validate_host_packages.py` "
                "tests that decision. The render step writes the verdict to `cases`, and every "
                "gate between it and the cases reads that output. The image and cases steps "
                "carry no `if:` of their own, so the job's `run-cases` gate decides them."
            ),
            offence=judge(_cases_gate_problems),
            red=mutants(
                CI,
                a_render_step_that_drops_the_verdict=edit_steps(
                    BUILD_JOB, 'echo "cases=$cases"', 'echo "cases=false"'
                ),
                a_run_cases_output_that_ignores_cases=lambda wf: wf["jobs"][BUILD_JOB][
                    "outputs"
                ].update({"run-cases": "${{ steps.render.outputs.changed }}"}),
                a_build_step_that_ignores_cases=edit_steps(
                    BUILD_JOB, f" || {CASES_READ}", ""
                ),
                a_legs_job_that_ignores_run_cases=lambda wf: wf["jobs"][
                    LEGS_JOB
                ].update({"if": "${{ true }}"}),
                an_image_step_with_its_own_condition=_set_if(
                    LEGS_JOB, IMAGE_STEP, "always()"
                ),
                a_start_step_with_its_own_condition=_set_if(
                    LEGS_JOB, START_STEP, "always()"
                ),
                a_bootstrap_image_step_with_its_own_condition=_set_if(
                    BOOTSTRAP_JOB, IMAGE_STEP, "false"
                ),
                a_bootstrap_job_that_ignores_run_cases=lambda wf: wf["jobs"][
                    BOOTSTRAP_JOB
                ].update({"if": "${{ true }}"}),
            ),
        )
    ),
)
