"""Each workflow `scheduled_report.REPORTS` names hands its result to a guarded `report` job.

The tool keys its issue on the workflow's `name:`, which matches each file's basename here.
"""

from _row_table import Census, Subject, tracked
from _workflow_rows import jobs, judge, mutants, report_job_problems, runs, steps
from dev.scheduled_report import REPORTS

REPORTED = tuple(f".github/workflows/{name}.yml" for name in REPORTS)
CANARY = ".github/workflows/renovate-config-canary.yml"
HOST_IMAGE = ".github/workflows/host-test-image.yml"


def _problems(wf: dict) -> list[str]:
    found = report_job_problems(wf)
    report = jobs(wf).get("report", {})
    if not any("scripts/dev/scheduled_report.py" in runs(s) for s in steps(report)):
        found.append("the report job does not run scheduled_report.py")
    if (report.get("permissions") or {}).get("issues") != "write":
        found.append("the report job cannot write issues")
    return found


SCHEDULED_REPORT_ROWS = (
    Census(
        name="scheduled-workflows-report-through-an-issue",
        reason=(
            "No deploy gate reads these workflows' scheduled runs, so a red one reaches the "
            "operator only through the issue scheduled_report.py keeps. The report job must "
            "run after a red run and speak only for master."
        ),
        files=lambda: tracked(*REPORTED),
        offence=judge(_problems),
        must_find=frozenset(REPORTED),
        green=tuple(Subject(path) for path in REPORTED),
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
                a_report_from_any_branch=lambda wf: jobs(wf)["report"].update(
                    {"if": "${{ always() }}"}
                ),
                a_report_that_cannot_write_issues=lambda wf: jobs(wf)["report"].update(
                    {"permissions": {"contents": "read"}}
                ),
            ),
        ),
    ),
)
