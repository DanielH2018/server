"""The test tables the nightly sweep stores for CI's plan, as a census row.

`test_census_rows_workflows.py` runs `HANDOFF_ROWS`. The row's red half is the real file with
one property broken.
"""

from collections.abc import Callable

from _ci_job_rows import SWEEP
from _row_table import Census, Subject, tracked
from _workflow_rows import (
    Workflow,
    condition,
    jobs,
    judge,
    mutants,
    runs,
    steps,
)
from lib import suite_tables


TRACED_TEST = "scripts/dev/tests/ci/test_affected_record_traced.py"


def _tables_problems(wf: Workflow) -> list[str]:
    job = jobs(wf).get("tables", {})
    scripts = [runs(s) for s in steps(job)]
    found = [
        f"the tables job never runs `{command}`"
        for command in ("--fetch", "--refresh-runner")
        if not any(command in script for script in scripts)
    ]
    records = [s for s in steps(job) if "affected_tests.py record" in runs(s)]
    if len(records) != 1:
        return [*found, "the tables job does not record the affected-tests table once"]
    if "tests/" in runs(records[0]):
        found.append("the tables job records only the modules it names")
    if "!cancelled()" not in condition(records[0]):
        found.append("a failed weights refresh skips the recording")
    uploads = [
        s
        for s in steps(job)
        if (s.get("with") or {}).get("name") == suite_tables.STORE_ARTIFACT
    ]
    if len(uploads) != 1:
        return [*found, f"the tables job stores no {suite_tables.STORE_ARTIFACT}"]
    if uploads[0]["with"].get("path") != f"{suite_tables.TABLES_DIR}/":
        found.append("the tables job stores a directory no table is written to")
    traced = [s for s in steps(job) if TRACED_TEST in runs(s)]
    if len(traced) != 1:
        return [*found, "the tables job does not check the recorder against a trace"]
    for step, what in ((records[0], "recording"), (traced[0], "trace check")):
        if f"steps.{step.get('id')}.outcome == 'success'" not in condition(uploads[0]):
            found.append(f"a failed {what} is stored")
    return found


def _tables_step(find: str) -> Callable[[Workflow], dict]:
    return lambda wf: next(s for s in steps(jobs(wf)["tables"]) if find in runs(s))


def _sweep_row(**row) -> dict:
    return {
        "files": lambda: tracked(SWEEP),
        "must_find": frozenset({SWEEP}),
        "green": (Subject(SWEEP),),
        **row,
    }


HANDOFF_ROWS = (
    Census(
        **_sweep_row(
            name="pytest-sweep-rebuilds-the-test-tables",
            reason=(
                "CI and landings select and pack from tables kept outside git, and this job is "
                "their one writer. It merges CI's measured seconds into the stored weights, "
                "records every module, and stores both under the name `lib/suite_tables.py` "
                "fetches, only when the recording succeeded."
            ),
            offence=judge(_tables_problems),
            red=mutants(
                SWEEP,
                a_job_that_never_fetches=lambda wf: _tables_step("--fetch")(wf).update(
                    run="true"
                ),
                a_recording_a_failed_refresh_skips=lambda wf: _tables_step(
                    "affected_tests.py record"
                )(wf).pop("if"),
                a_recording_of_one_module=lambda wf: _tables_step(
                    "affected_tests.py record"
                )(wf).update(
                    run="uv run python scripts/dev/affected_tests.py record tests/x.py"
                ),
                a_job_that_stores_nothing=lambda wf: steps(jobs(wf)["tables"]).pop(),
                a_store_after_a_failed_recording=lambda wf: steps(jobs(wf)["tables"])[
                    -1
                ].update({"if": "${{ !cancelled() }}"}),
                a_job_that_skips_the_trace_check=lambda wf: _tables_step(TRACED_TEST)(
                    wf
                ).update(run="true"),
            ),
        )
    ),
)
