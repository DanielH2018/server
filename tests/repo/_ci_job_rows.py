"""The CI workflow's gating steps, pytest job and concurrency group, as census rows.

`test_census_rows_workflows.py` runs `CI_JOB_ROWS`. Each row's red half is the real file with
one property broken.
"""

from collections.abc import Callable
from pathlib import PurePosixPath

from _actions_expressions import interpolate
from _ci_workflow_rows import GATE_JOB, ci_job, ci_row
from _pytest.assertion.rewrite import PYC_TAIL
from _row_table import Census
from _workflow_rows import (
    CI,
    Workflow,
    checkouts,
    judge,
    jobs,
    load,
    mutants,
    steps,
    uses,
)

PYTEST_JOB = "pytest"
RESTORE = "actions/cache/restore"
SAVE = "actions/cache/save"
CACHE = "actions/cache"
SWEEP = ".github/workflows/pytest-sweep.yml"
# The steps of a gating job that report only, so their failure is not a verdict.
SOFT_STEPS = frozenset(
    {
        "Check out the pushed tree",
        "Notice: CLAUDE.md sections citing atoms this PR moved",
        "Notice step failed",
        "Upload notice failure",
        "Write the slowest hooks to the job summary",
        "Stack the batch's members",
        "Record the tested tree on the PR head",
        "Record the tested tree on each batch member's head",
    }
)
REF_ONLY_GROUP = "${{ github.workflow }}-${{ github.ref }}"
NO_DISPATCH_ARM = (
    "${{ github.workflow }}-${{ github.event_name == 'pull_request' "
    "&& github.ref || github.sha }}"
)


def _fetch_depth_problems(wf: Workflow) -> list[str]:
    depths = [
        (s.get("with") or {}).get("fetch-depth")
        for s in checkouts(ci_job(wf, PYTEST_JOB))
    ]
    if depths == [0]:
        return []
    return [f"the {PYTEST_JOB} job's checkouts fetch {depths}, not [0]"]


def _pytest_checkouts(wf: Workflow) -> list[dict]:
    return checkouts(wf["jobs"][PYTEST_JOB])


def _set_fetch_depth(depth: int) -> Callable[[Workflow], None]:
    def mutate(wf: Workflow) -> None:
        for step in _pytest_checkouts(wf):
            step["with"]["fetch-depth"] = depth

    return mutate


def _unset_fetch_depth(wf: Workflow) -> None:
    for step in _pytest_checkouts(wf):
        del step["with"]["fetch-depth"]


def _drop_the_checkout(wf: Workflow) -> None:
    job = wf["jobs"][PYTEST_JOB]
    job["steps"] = [s for s in steps(job) if not uses(s, "actions/checkout")]


def _soft_step_problems(wf: Workflow) -> list[str]:
    needs = ci_job(wf, GATE_JOB).get("needs") or []
    return [
        f"{job_id}: {step.get('name')!r} cannot fail its job"
        for job_id in [*needs, GATE_JOB]
        for step in steps(ci_job(wf, job_id))
        if "continue-on-error" in step and step.get("name") not in SOFT_STEPS
    ]


def _concurrency(wf: Workflow) -> dict:
    found = wf.get("concurrency")
    return found if isinstance(found, dict) else {}


def _concurrency_problems(wf: Workflow) -> list[str]:
    fields = _concurrency(wf)

    def read(field: str, event: str, ref: str, sha: str, run_id: str) -> str:
        github = {"event_name": event, "ref": ref, "sha": sha, "run_id": run_id}
        context = {"github": {"workflow": "CI", **github}}
        return interpolate(fields.get(field, ""), context).lower()

    push = read("group", "push", "master", "a", "1")
    pull_request = read("group", "pull_request", "pr", "a", "1")
    claims = {
        "two master pushes share a group": (
            push != read("group", "push", "master", "b", "2")
        ),
        "a dispatch joins the push group of its commit": (
            push != read("group", "workflow_dispatch", "master", "a", "2")
        ),
        "a pull request's next run does not join its group": (
            pull_request == read("group", "pull_request", "pr", "b", "2")
        ),
        "two pull requests share a group": (
            pull_request != read("group", "pull_request", "other", "a", "2")
        ),
    }
    cancels = {
        event
        for event in ("push", "pull_request", "workflow_dispatch")
        if read("cancel-in-progress", event, "ref", "a", "1") == "true"
    }
    claims[f"the events that cancel a run in progress are {sorted(cancels)}"] = (
        cancels == {"pull_request"}
    )
    return [problem for problem, holds in claims.items() if not holds]


def _set_concurrency(**fields: object) -> Callable[[Workflow], None]:
    return lambda wf: wf["concurrency"].update(fields)


def rewrite_step(job: dict, action: str) -> dict | None:
    """The first `action` step of `job` whose path glob matches a rewritten module."""
    rewritten = PurePosixPath("tests/repo/__pycache__/test_x" + PYC_TAIL)
    for step in steps(job):
        path = str((step.get("with") or {}).get("path", ""))
        if uses(step, action) and any(rewritten.full_match(g) for g in path.split()):
            return step
    return None


def ci_rewrite_restore(wf: Workflow) -> dict | None:
    return rewrite_step(ci_job(wf, PYTEST_JOB), RESTORE)


def sweep_rewrite_save(wf: Workflow) -> dict | None:
    return rewrite_step(jobs(wf).get("sweep", {}), SAVE)


def rewrite_cache_link_problems(restore: dict | None, save: dict | None) -> list[str]:
    """What keeps ci.yml's rewrite-cache restore from reading the sweep's saved entry."""
    if restore is None or save is None:
        return [
            f"no rewrite-cache restore in {CI}, or no rewrite-cache save in {SWEEP}"
        ]
    found = []
    if restore["with"].get("path") != save["with"].get("path"):
        found.append("the restore path differs from the path the sweep saves")
    prefix, key = (
        str(restore["with"].get("restore-keys") or ""),
        str(save["with"]["key"]),
    )
    if not prefix or not key.startswith(prefix):
        found.append(
            f"restore-keys {prefix!r} is not a prefix of the sweep's key {key!r}"
        )
    return found


def _rewrite_cache_problems(wf: Workflow) -> list[str]:
    job = ci_job(wf, PYTEST_JOB)
    saves = [
        f"a {PYTEST_JOB} leg saves the rewrite cache through {action}"
        for action in (SAVE, CACHE)
        if rewrite_step(job, action) is not None
    ]
    link = rewrite_cache_link_problems(
        ci_rewrite_restore(wf), sweep_rewrite_save(load(SWEEP))
    )
    return saves + link


def _add_leg_save(action: str) -> Callable[[Workflow], None]:
    """A mutation that appends a copy of the restore step that uses `action` instead."""

    def mutate(wf: Workflow) -> None:
        restore = ci_rewrite_restore(wf)
        assert restore is not None
        save = {**restore, "uses": restore["uses"].replace(RESTORE, action)}
        steps(wf["jobs"][PYTEST_JOB]).append(save)

    return mutate


def _edit_restore(**fields: object) -> Callable[[Workflow], None]:
    """A mutation that sets keys of `with` on the pytest job's rewrite-cache restore step."""

    def mutate(wf: Workflow) -> None:
        step = ci_rewrite_restore(wf)
        assert step is not None
        step["with"].update(fields)

    return mutate


def _drop_restore_keys(wf: Workflow) -> None:
    step = ci_rewrite_restore(wf)
    assert step is not None
    step["with"].pop("restore-keys")


CI_JOB_ROWS = (
    Census(
        **ci_row(
            name="ci-gating-steps-can-fail-their-job",
            reason=(
                "`continue-on-error` turns a failed step green, so on a step that tests or "
                "checks it merges a red PR. SOFT_STEPS names each step that only reports."
            ),
            offence=judge(_soft_step_problems),
            red=mutants(
                CI,
                a_suite_that_cannot_fail=lambda wf: next(
                    s
                    for s in steps(wf["jobs"][PYTEST_JOB])
                    if s.get("name") == "Run the test suite"
                ).update({"continue-on-error": True}),
            ),
        )
    ),
    Census(
        **ci_row(
            name="ci-pytest-job-checks-out-full-history",
            reason=(
                "`test_no_allowlist_entry_rose_against_the_merge_base` in "
                "`test_allowlist_ratchets.py` skips when `origin/master` is unresolvable. On "
                "the runner it resolves only because the `pytest` job checks out with "
                "`fetch-depth: 0`. A `fetch-depth: 1`, or an omitted line, is a depth-1 clone: "
                "the anti-raise half of the ratchet becomes a skip with CI still green, which "
                "is the repo's own non-vacuity failure class. This row asserts the workflow "
                "shape instead of failing inside the ratchet on `CI`, because an env-gated "
                "failure there would hardcode an assumption about the environment into a test "
                "that has none. A checkout the parse missed reads as an empty list, so the "
                "job must hold exactly one checkout."
            ),
            offence=judge(_fetch_depth_problems),
            red=mutants(
                CI,
                a_shallow_checkout=_set_fetch_depth(1),
                a_checkout_with_no_fetch_depth=_unset_fetch_depth,
                a_pytest_job_with_no_checkout=_drop_the_checkout,
            ),
        )
    ),
    Census(
        **ci_row(
            name="ci-master-push-groups-by-commit",
            reason=(
                "Every master SHA needs its own CI verdict, and a commit with none reads "
                "`cancelled` forever. GitHub keeps one pending run per concurrency group, so "
                "two pushes in one group, or a dispatch in a push's, evict a queued run. "
                "`cancel-in-progress: false` does not prevent that. A pull request groups by "
                "ref and cancels itself, so a force-push supersedes its own earlier run."
            ),
            offence=judge(_concurrency_problems),
            red=mutants(
                CI,
                a_group_keyed_on_the_ref=_set_concurrency(group=REF_ONLY_GROUP),
                a_workflow_with_no_concurrency=lambda wf: wf.pop("concurrency"),
                a_group_without_a_dispatch_arm=_set_concurrency(group=NO_DISPATCH_ARM),
                a_group_keyed_on_the_commit_alone=_set_concurrency(
                    group="${{ github.workflow }}-${{ github.sha }}"
                ),
                cancel_in_progress_on_every_event=_set_concurrency(
                    **{"cancel-in-progress": True}
                ),
            ),
        )
    ),
    Census(
        **ci_row(
            name="ci-rewrite-cache-restores-the-nightly-sweeps-entry",
            reason=(
                "No leg saves the rewrite cache: the nightly sweep in pytest-sweep.yml saves "
                "one entry over every module on master, which every leg of every event can "
                "read, whatever its shard packed. A leg's save, through `actions/cache/save` or "
                "the combined `actions/cache`, would hold its shard alone and become the newest "
                "match for every leg's `restore-keys`. The restore reads the path the sweep saves, "
                "byte for byte, since the cache version hashes the path, and its `restore-keys` "
                "is a prefix of the sweep's key, so it takes the newest sweep entry. A shard or "
                "a lock hash in the prefix would match no sweep entry."
            ),
            offence=judge(_rewrite_cache_problems),
            red=mutants(
                CI,
                restore_keys_that_name_the_shard=_edit_restore(
                    **{
                        "restore-keys": "pytest-rewrite-${{ runner.os }}-shard${{ matrix.shard }}-"
                    }
                ),
                restore_keys_that_hash_the_lock=_edit_restore(
                    **{
                        "restore-keys": "pytest-rewrite-${{ runner.os }}-${{ hashFiles('uv.lock') }}-"
                    }
                ),
                a_restore_with_no_restore_keys=_drop_restore_keys,
                a_restore_of_another_path=_edit_restore(path="**/__pycache__/*.pyc"),
                a_leg_that_saves_the_cache=_add_leg_save(SAVE),
                a_leg_that_also_caches_through_actions_cache=_add_leg_save(CACHE),
            ),
        )
    ),
)
