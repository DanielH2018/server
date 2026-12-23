"""What one CI job hands another, as census rows: the case jobs' homelab-tools cache, and
the test tables, which the nightly sweep stores and CI's plan hands to its pytest legs.

`test_census_rows_workflows.py` runs `HANDOFF_ROWS`. Each row's red half is the real file with
one property broken.
"""

import re
from collections.abc import Callable

from _ci_workflow_rows import (
    BUILD_JOB,
    CASE_JOBS,
    CASES_ENTRY,
    CASES_STEP,
    HANDOFF,
    HANDOFF_USES,
    LEGS_JOB,
    ci_job,
    ci_row,
    drop_the_hand_off,
    edit_steps,
    named_steps,
)
from _ci_job_rows import SWEEP
from _row_table import Census, Subject, tracked
from _workflow_rows import (
    CI,
    Workflow,
    condition,
    jobs,
    judge,
    mutants,
    runs,
    steps,
    uses,
)
from lib import suite_tables

BUILD_TOOLS_KEY = f"${{{{ needs.{BUILD_JOB}.outputs.tools-key }}}}"
SEED = 'seed=(--tools-cache "$RUNNER_TEMP/tools-cache")'

PLAN_TABLES = "pytest-plan-tables"
PLAN_HANDED_OVER = "needs.pytest_plan.outputs.tables != ''"
TRACED_TEST = "scripts/dev/tests/ci/test_affected_record_traced.py"

TAR_COMMAND = re.compile(r'host-packages-build\.tar" -C "\$RUNNER_TEMP" (.*)')


def _artifact_steps(job: dict, action: str) -> list[dict]:
    return [
        s
        for s in steps(job)
        if uses(s, action) and (s.get("with") or {}).get("name") == PLAN_TABLES
    ]


def _fetch_step(wf: Workflow) -> dict:
    return next(s for s in steps(ci_job(wf, "pytest_plan")) if "--fetch" in runs(s))


def _plan_tables_problems(wf: Workflow) -> list[str]:
    plan, legs = ci_job(wf, "pytest_plan"), ci_job(wf, "pytest")
    found = []
    fetches = [
        (job_id, step)
        for job_id, job in jobs(wf).items()
        for step in steps(job)
        if "--fetch" in runs(step)
    ]
    if [job_id for job_id, _ in fetches] != ["pytest_plan"]:
        found.append("the plan is not the one job that fetches the test tables")
    elif "if" in fetches[0][1]:
        found.append("the plan does not fetch the tables on every event")
    if (plan.get("permissions") or {}).get("actions") != "read":
        found.append("the plan's token cannot read the stored tables")
    uploads = _artifact_steps(plan, "actions/upload-artifact")
    downloads = _artifact_steps(legs, "actions/download-artifact")
    if len(uploads) != 1 or len(downloads) != 1:
        return [*found, f"the plan does not hand {PLAN_TABLES} to the legs"]
    if PLAN_TABLES == suite_tables.STORE_ARTIFACT:
        found.append("the hand-over reuses the store's name")
    if downloads[0]["with"].get("path") != suite_tables.TABLES_DIR:
        found.append("the legs put the tables where no reader looks")
    if downloads[0].get("if") != PLAN_HANDED_OVER:
        found.append("a leg does not take the tables exactly when the plan has them")
    if "continue-on-error" in downloads[0]:
        found.append("a leg with a failed download runs without the others' tables")
    return found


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


def _tools_cache_problems(wf: Workflow) -> list[str]:
    build = ci_job(wf, BUILD_JOB)
    build_run = "\n".join(runs(s) for s in steps(build))
    found = []
    if '--cache "$RUNNER_TEMP/tools-cache"' not in build_run:
        found.append("the build no longer fetches into the tools-cache directory")
    tar = TAR_COMMAND.findall(build_run)
    if len(tar) != 1:
        found.append(f"the build has {len(tar)} hand-off tar commands, not one")
    elif "tools-cache" in tar[0]:
        found.append("the hand-off tar carries the tools cache")
    if (build.get("outputs") or {}).get("tools-key") != (
        "${{ steps.tools-key.outputs.key }}"
    ):
        found.append(f"{BUILD_JOB} no longer outputs `tools-key` from its key step")
    for name in CASE_JOBS:
        found += _case_job_restore_problems(name, ci_job(wf, name))
    return found


def _case_job_restore_problems(name: str, job: dict) -> list[str]:
    calls = [s for s in steps(job) if uses(s, HANDOFF_USES)]
    if len(calls) != 1:
        return [f"{name} runs the hand-off action in {len(calls)} steps, not one"]
    found = []
    if calls[0].get("with") != {"tools-key": BUILD_TOOLS_KEY}:
        found.append(f"{name} passes the hand-off a key other than the build's own")
    cases = [s for s in steps(job) if CASES_ENTRY in runs(s)]
    if not cases:
        found.append(f"{name} runs no cases")
    hit = f"${{{{ steps.{calls[0].get('id')}.outputs.cache-hit }}}}"
    for step in cases:
        if (step.get("env") or {}).get("TOOLS_CACHE_HIT") != hit:
            found.append(f"{name}'s cases step does not read the hand-off's cache-hit")
        if SEED not in runs(step):
            found.append(f"{name}'s cases step does not seed from the restored cache")
    return found


def _handoff_restore_problems(action: Workflow) -> list[str]:
    restores = [
        s for s in steps(action.get("runs") or {}) if uses(s, "actions/cache/restore")
    ]
    if len(restores) != 1:
        return [f"the hand-off action restores in {len(restores)} steps, not one"]
    found = []
    if restores[0].get("with") != {
        "path": "${{ runner.temp }}/tools-cache",
        "key": "${{ inputs.tools-key }}",
    }:
        found.append(
            "the restore reads a path or key other than the caller's tools-key"
        )
    if (restores[0].get("env") or {}).get("SEGMENT_DOWNLOAD_TIMEOUT_MINS") != "2":
        found.append("a stalled restore segment does not end after 2 minutes")
    hit = ((action.get("outputs") or {}).get("cache-hit") or {}).get("value")
    if hit != f"${{{{ steps.{restores[0].get('id')}.outputs.cache-hit }}}}":
        found.append("the `cache-hit` output does not read the restore step")
    return found


def _tar_the_tools_cache(wf: Workflow) -> None:
    for step in steps(wf["jobs"][BUILD_JOB]):
        step["run"] = TAR_COMMAND.sub(lambda m: m.group(0) + " tools-cache", runs(step))


def _restore_another_key(wf: Workflow) -> None:
    for step in steps(wf["jobs"][LEGS_JOB]):
        if uses(step, HANDOFF_USES):
            step["with"]["tools-key"] = "tools-${{ runner.os }}"


def _restore_step(action: Workflow) -> dict:
    return next(s for s in steps(action["runs"]) if uses(s, "actions/cache/restore"))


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
    Census(
        **ci_row(
            name="ci-pytest-legs-take-the-test-tables-from-the-plan",
            reason=(
                "Each leg packs and selects from the test tables, which are outside git. A leg "
                "holding other tables than the rest leaves modules in no leg with every check "
                "green. So `pytest_plan` alone fetches them, on every event, hands them over "
                "under a name the store's reader does not list, and each leg takes them or fails."
            ),
            offence=judge(_plan_tables_problems),
            red=mutants(
                CI,
                a_leg_that_fetches_for_itself=lambda wf: steps(
                    jobs(wf)["pytest"]
                ).append({"run": "python3 scripts/dev/pytest_shard.py --fetch"}),
                a_fetch_on_pull_requests_only=lambda wf: _fetch_step(wf).update(
                    {"if": "github.event_name == 'pull_request'"}
                ),
                a_plan_that_cannot_read_artifacts=lambda wf: jobs(wf)[
                    "pytest_plan"
                ].pop("permissions"),
                a_leg_that_takes_nothing=lambda wf: steps(jobs(wf)["pytest"]).remove(
                    _artifact_steps(jobs(wf)["pytest"], "actions/download-artifact")[0]
                ),
                a_leg_that_shrugs_off_a_failed_download=lambda wf: _artifact_steps(
                    jobs(wf)["pytest"], "actions/download-artifact"
                )[0].update({"continue-on-error": True}),
            ),
        )
    ),
    Census(
        **ci_row(
            name="ci-cases-legs-restore-the-cache-the-build-fetched",
            reason=(
                "A pin the build fetched is not requested again by a case job. Each case job "
                "restores it through `.github/actions/host-packages-handoff` under the "
                "build's own key, not from the hand-off tar."
            ),
            offence=judge(_tools_cache_problems),
            red=mutants(
                CI,
                a_build_that_fetches_outside_the_cache=edit_steps(
                    BUILD_JOB, '--cache "$RUNNER_TEMP/tools-cache"', "--no-cache"
                ),
                a_tar_that_carries_the_cache=_tar_the_tools_cache,
                a_build_that_stops_outputting_the_key=lambda wf: wf["jobs"][BUILD_JOB][
                    "outputs"
                ].pop("tools-key"),
                a_legs_restore_under_another_key=_restore_another_key,
                a_cases_step_that_ignores_the_cache_hit=lambda wf: [
                    s["env"].pop("TOOLS_CACHE_HIT")
                    for s in named_steps(wf["jobs"][LEGS_JOB], CASES_STEP)
                ],
                a_cases_step_that_does_not_seed=edit_steps(LEGS_JOB, SEED, "seed=()"),
                a_k3s_job_without_the_hand_off=drop_the_hand_off("k3s_download"),
            ),
        )
    ),
    Census(
        name="ci-hand-off-action-restores-under-the-callers-key",
        reason=(
            "The hand-off action restores the build's homelab-tools cache under the "
            "`tools-key` its caller passes, which is the key the build saved under, and its "
            "`cache-hit` output reports that restore. A segment stalled for 2 minutes ends "
            "the restore as a miss rather than holding the leg for the 10-minute default."
        ),
        files=lambda: tracked(HANDOFF),
        must_find=frozenset({HANDOFF}),
        green=(Subject(HANDOFF),),
        offence=judge(_handoff_restore_problems),
        red=mutants(
            HANDOFF,
            a_restore_under_a_fixed_key=lambda action: _restore_step(action)[
                "with"
            ].update(key="tools-${{ runner.os }}"),
            a_cache_hit_from_another_step=lambda action: action["outputs"][
                "cache-hit"
            ].update(value="${{ steps.other.outputs.cache-hit }}"),
            a_restore_under_the_default_segment_timeout=lambda action: _restore_step(
                action
            ).pop("env"),
        ),
    ),
)
