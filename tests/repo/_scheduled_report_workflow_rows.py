"""Each scheduled workflow hands its result to a guarded `report` job.

`scheduled_report.WORKFLOWS` names each reported workflow by its `name:`, which matches each
file's basename here. Every workflow with a `schedule:` trigger is in `WORKFLOWS` or in
`UNREPORTED`.
"""

from pathlib import PurePosixPath

from _row_table import Census, Subject, tracked
from _workflow_rows import (
    condition,
    jobs,
    judge,
    mutants,
    parsed,
    report_job_problems,
    runs,
    steps,
    triggers,
)
from dev.scheduled_report import WORKFLOWS

CANARY = ".github/workflows/renovate-config-canary.yml"
SWEEP = ".github/workflows/pytest-sweep.yml"
CHECK_STEPS = (
    "Check the recorded break-glass kit's stamp",
    "Check for duplicated blocks the baseline does not hold",
)
HOST_IMAGE = ".github/workflows/host-test-image.yml"
REPORTED = frozenset(
    {
        SWEEP,
        ".github/workflows/prune-artifacts.yml",
        CANARY,
        HOST_IMAGE,
        ".github/workflows/stale-branches.yml",
    }
)
UNREPORTED = {
    # DECIDED: a failed scheduled promote opens no issue. A run that fails leaves a green master
    # commit unpromoted, and PromotionStalled in
    # k8s/roles/observability/files/rules/deploy-pipeline.yaml pages on that age once the
    # reboot window closes, whichever event started the run. A hold that stops it pages as
    # DeployHoldActive.
    "promote": "PromotionStalled pages on the commit a failed scheduled run left unpromoted",
}
_NIGHTLY = "on:\n  schedule:\n    - cron: '0 0 * * *'\njobs: {}\n"


def _report_problems(wf: dict) -> list[str]:
    found = report_job_problems(wf)
    if "schedule" not in triggers(wf):
        found.append(
            "the workflow has no schedule, so its overdue watch always reads stopped"
        )
    report = jobs(wf).get("report", {})
    if not any("scripts/dev/scheduled_report.py" in runs(s) for s in steps(report)):
        found.append("the report job does not run scheduled_report.py")
    granted = report.get("permissions") or {}
    if granted.get("issues") != "write":
        found.append("the report job cannot write issues")
    if granted.get("actions") != "read":
        found.append("the report job cannot read the runs its overdue watch checks")
    checkout = next(
        (s for s in steps(report) if "actions/checkout" in str(s.get("uses"))), {}
    )
    options = checkout.get("with") or {}
    if options.get("fetch-depth") != 0:
        found.append(
            "the report job's checkout is shallow, so the watch cannot read when a workflow was added"
        )
    if options.get("filter") != "blob:none":
        found.append(
            "the report job's checkout downloads every file version, which the watch never reads"
        )
    watch = [s for s in steps(report) if "scheduled_report.py watch" in runs(s)]
    if not any("always()" in condition(s) for s in watch):
        found.append("no step runs the overdue watch after a failed report")
    return found


def _step_names(job: dict) -> set[str]:
    return {str(s.get("name")) for s in steps(job)}


def _checks_apart_problems(wf: dict) -> list[str]:
    found = []
    for name in CHECK_STEPS:
        if name not in _step_names(jobs(wf).get("checks", {})):
            found.append(f"{name!r} is not a step of the checks job")
        if name in _step_names(jobs(wf).get("sweep", {})):
            found.append(
                f"{name!r} runs in the sweep job, whose result is the test report's"
            )
    report = jobs(wf).get("report", {})
    if "checks" not in (report.get("needs") or []):
        found.append("the report job does not wait on the checks job")
    files_checks = any(
        '"$GITHUB_WORKFLOW-checks"' in runs(s)
        and (s.get("env") or {}).get("RESULT") == "${{ needs.checks.result }}"
        and "always()" in condition(s)
        for s in steps(report)
    )
    if not files_checks:
        found.append("no step files the checks job's result under its own report")
    return found


def _move_kit_step_into_sweep(wf: dict) -> None:
    checks = jobs(wf)["checks"]["steps"]
    kit = next(s for s in checks if s.get("name") == CHECK_STEPS[0])
    checks.remove(kit)
    jobs(wf)["sweep"]["steps"].append(kit)


def _drop_checks_report(wf: dict) -> None:
    report = jobs(wf)["report"]["steps"]
    report[:] = [s for s in report if '"$GITHUB_WORKFLOW-checks"' not in runs(s)]


def _unreported(subject: Subject) -> list[str]:
    name = PurePosixPath(subject.rel).stem
    if "schedule" not in triggers(parsed(subject)):
        return []
    if name in WORKFLOWS or name in UNREPORTED:
        return []
    return [f"scheduled workflow {name!r} is in neither WORKFLOWS nor UNREPORTED"]


SCHEDULED_REPORT_ROWS = (
    Census(
        name="scheduled-workflows-report-through-an-issue",
        reason=(
            "No deploy gate reads these workflows' scheduled runs, so a red one reaches the "
            "operator only through the issue scheduled_report.py keeps. The report job must "
            "run after a red run and speak only for master. The workflow keeps its "
            "`schedule:`, which the report jobs' overdue watch reads the allowed gap from."
        ),
        files=lambda: tracked(*(f".github/workflows/{name}.yml" for name in WORKFLOWS)),
        offence=judge(_report_problems),
        must_find=REPORTED,
        green=tuple(Subject(path) for path in sorted(REPORTED)),
        red=(
            *mutants(
                CANARY,
                a_canary_with_no_report=lambda wf: jobs(wf).pop("report"),
                a_canary_with_no_watch=lambda wf: jobs(wf)["report"]["steps"].pop(),
                a_report_that_skips_a_red_canary=lambda wf: jobs(wf)["report"].update(
                    {"if": "${{ github.ref == 'refs/heads/master' }}"}
                ),
            ),
            *mutants(
                HOST_IMAGE,
                a_publisher_with_no_report=lambda wf: jobs(wf).pop("report"),
                a_publisher_with_no_schedule=lambda wf: triggers(wf).pop("schedule"),
                a_report_with_a_shallow_checkout=lambda wf: jobs(wf)["report"]["steps"][
                    0
                ]["with"].update({"fetch-depth": 1}),
                a_report_that_clones_every_blob=lambda wf: jobs(wf)["report"]["steps"][
                    0
                ]["with"].pop("filter"),
                a_report_that_cannot_read_runs=lambda wf: jobs(wf)["report"][
                    "permissions"
                ].pop("actions"),
                a_report_from_any_branch=lambda wf: jobs(wf)["report"].update(
                    {"if": "${{ always() }}"}
                ),
                a_report_that_cannot_write_issues=lambda wf: jobs(wf)["report"].update(
                    {"permissions": {"contents": "read"}}
                ),
            ),
        ),
    ),
    Census(
        name="pytest-sweep-reports-its-checks-apart-from-its-tests",
        reason=(
            "The kit stamp and duplicated-block checks run in their own job, and the report "
            "files that job's result under its own issue. In the sweep job they would turn the "
            "test issue red while every test passed, and a suite that hits its time limit "
            "would skip them."
        ),
        files=lambda: tracked(SWEEP),
        offence=judge(_checks_apart_problems),
        must_find=frozenset({SWEEP}),
        green=(Subject(SWEEP),),
        red=mutants(
            SWEEP,
            a_kit_stamp_in_the_sweep_job=_move_kit_step_into_sweep,
            a_report_that_does_not_wait_on_checks=lambda wf: jobs(wf)["report"].update(
                needs="sweep"
            ),
            a_report_with_no_checks_step=_drop_checks_report,
        ),
    ),
    Census(
        name="scheduled-workflows-are-reported",
        reason=(
            "A workflow with a `schedule:` trigger and no REPORTS entry fails with nobody "
            "told but GitHub's notification. UNREPORTED names each exception and why."
        ),
        files=lambda: tracked(".github/workflows/*.yml"),
        offence=_unreported,
        must_find=REPORTED | {".github/workflows/promote.yml"},
        green=(
            *(Subject(path) for path in sorted(REPORTED)),
            Subject(".github/workflows/promote.yml"),
            Subject(".github/workflows/on-push.yml", "on: push\njobs: {}\n"),
        ),
        red=(Subject(".github/workflows/nightly.yml", _NIGHTLY),),
    ),
)
