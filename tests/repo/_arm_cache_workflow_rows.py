"""The `arm-caches` workflow saves on master what `ci.yml`'s pytest legs restore on arm64.

A key that differs between the two leaves the workflow green and every leg cold, so the row
holds the runner, the environment and the setup steps of the two jobs equal.
"""

from _row_table import Census, Subject, tracked
from _workflow_rows import CI, Workflow, jobs, judge, load, mutants, steps, triggers

ARM_CACHES = ".github/workflows/arm-caches.yml"
CACHING_ACTIONS = ("$/.github/actions/setup", "$/.github/actions/pytest-tools")


def _caching_steps(job: dict) -> list[tuple[object, object]]:
    return [
        (s.get("uses"), s.get("with"))
        for s in steps(job)
        if s.get("uses") in CACHING_ACTIONS
    ]


def _arm_cache_problems(wf: Workflow) -> list[str]:
    leg = jobs(load(CI))["pytest"]
    save = jobs(wf).get("save", {})
    found = [
        f"the save job's {key} is {save.get(key)}, and the pytest legs' is {leg.get(key)}"
        for key in ("runs-on", "env")
        if save.get(key) != leg.get(key)
    ]
    if _caching_steps(save) != _caching_steps(leg):
        found.append(f"the save job does not run {CACHING_ACTIONS} as the legs do")
    if triggers(wf).get("push") != {"branches": ["master"]}:
        found.append("the workflow does not run on every push to master")
    return found


ARM_CACHE_ROWS = (
    Census(
        name="arm-caches-saves-what-the-pytest-legs-restore",
        reason=(
            "A pull request restores its own caches and master's. No other master run uses this "
            "toolchain on arm64, so without this one every pytest leg compiles a package that "
            "has no arm64 wheel."
        ),
        files=lambda: tracked(ARM_CACHES),
        must_find=frozenset({ARM_CACHES}),
        green=(Subject(ARM_CACHES),),
        offence=judge(_arm_cache_problems),
        red=mutants(
            ARM_CACHES,
            another_architecture=lambda wf: jobs(wf)["save"].update(
                {"runs-on": "ubuntu-26.04"}
            ),
            another_uv_cache_name=lambda wf: jobs(wf)["save"].pop("env"),
            no_test_tools=lambda wf: jobs(wf)["save"]["steps"].pop(),
            only_some_pushes=lambda wf: triggers(wf)["push"].update(
                {"paths": ["uv.lock"]}
            ),
        ),
    ),
)
