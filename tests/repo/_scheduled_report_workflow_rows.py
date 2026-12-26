"""Each scheduled workflow hands its result to a guarded `report` job.

`scheduled_report.WORKFLOWS` names each reported workflow by its `name:`, which matches each
file's basename here. Every workflow with a `schedule:` trigger is in `WORKFLOWS` or in
`UNREPORTED`.
"""

from pathlib import PurePosixPath

from _row_table import Census, Subject, tracked
from _workflow_rows import (
    Workflow,
    condition,
    jobs,
    judge,
    mutants,
    parsed,
    runs,
    steps,
    triggers,
)
from dev.scheduled_report import WORKFLOWS

CANARY = ".github/workflows/renovate-config-canary.yml"
SWEEP = ".github/workflows/pytest-sweep.yml"
HOST_IMAGE = ".github/workflows/host-test-image.yml"
REPORTED = frozenset(
    {
        SWEEP,
        ".github/workflows/prune-artifacts.yml",
        CANARY,
        ".github/workflows/flux-deletion-drill-weekly.yml",
        HOST_IMAGE,
        ".github/workflows/stale-branches.yml",
    }
)
UNREPORTED = {
    # DECIDED: a failed scheduled promote opens no issue, because PromotionStalled in
    # k8s/roles/observability/files/rules/deploy-pipeline.yaml fires on the green commit it left
    # unpromoted, and DeployHoldActive fires on a hold that stops it.
    "promote": "PromotionStalled pages on the commit a failed scheduled run left unpromoted",
}
_NIGHTLY = "on:\n  schedule:\n    - cron: '0 0 * * *'\njobs: {}\n"


def _unread_results(report: dict, wf: Workflow) -> list[str]:
    """Each job whose red result no step of the report job files."""
    needs = report.get("needs") or []
    needed = {needs} if isinstance(needs, str) else set(needs)
    files = [s for s in steps(report) if "scheduled_report.py report" in runs(s)]
    read = " ".join(str((s.get("env") or {}).get("RESULT")) for s in files)
    found = [
        f"the report job does not need {name} and file its result"
        for name in jobs(wf)
        if name != "report"
        and not (
            name in needed
            and (f"needs.{name}.result" in read or "needs.*.result" in read)
        )
    ]
    if not all("always()" in condition(s) for s in files[1:]):
        found.append("a result is not filed after an earlier one failed to file")
    return found


def _report_problems(wf: dict) -> list[str]:
    report = jobs(wf).get("report", {})
    found = _unread_results(report, wf)
    if "github.ref == 'refs/heads/master'" not in condition(report):
        found.append("the report job does not stop at master")
    if "always()" not in condition(report):
        found.append("a red run does not reach the report")
    if "schedule" not in triggers(wf):
        found.append(
            "the workflow has no schedule, so its overdue watch always reads stopped"
        )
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


def _file_step(wf: dict) -> dict:
    return next(s for s in jobs(wf)["report"]["steps"] if "RESULT" in s.get("env", {}))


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
            "run after a red run, file every other job's result and speak only for master. The workflow keeps its "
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
                CANARY,
                a_result_read_from_a_job_that_does_not_exist=lambda wf: _file_step(wf)[
                    "env"
                ].update(RESULT="${{ needs.canary.result }}"),
            ),
            *mutants(
                SWEEP,
                a_report_that_does_not_wait_on_checks=lambda wf: jobs(wf)[
                    "report"
                ].update(needs=["sweep", "tables"]),
                a_report_with_no_checks_step=_drop_checks_report,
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
