"""Each scheduled workflow hands its result to a guarded `report` job.

`scheduled_report.WORKFLOWS` names each reported workflow by its `name:`, which matches each
file's basename here. Every workflow with a `schedule:` trigger is in `WORKFLOWS` or in
`UNREPORTED`.
"""

from pathlib import PurePosixPath

from _row_table import Census, Subject, tracked
from _workflow_rows import (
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
HOST_IMAGE = ".github/workflows/host-test-image.yml"
REPORTED = frozenset(
    {
        ".github/workflows/pytest-sweep.yml",
        ".github/workflows/prune-artifacts.yml",
        CANARY,
        HOST_IMAGE,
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
    return found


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
                a_report_that_skips_a_red_canary=lambda wf: jobs(wf)["report"].update(
                    {"if": "${{ github.ref == 'refs/heads/master' }}"}
                ),
            ),
            *mutants(
                HOST_IMAGE,
                a_publisher_with_no_report=lambda wf: jobs(wf).pop("report"),
                a_publisher_with_no_schedule=lambda wf: triggers(wf).pop("schedule"),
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
