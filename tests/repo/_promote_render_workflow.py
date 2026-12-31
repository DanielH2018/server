"""What the promote workflow's bundle rows read: constants, judges and mutations.

`_promote_render_workflow_rows.py` holds the rows. `_promote_workflow.py` holds the jobs,
guards and helpers every promote row module shares.
"""

from _promote_workflow import job, step_by
from _row_table import Subject, tracked
from _workflow_rows import (
    Workflow,
    condition,
    index_of,
    step_index,
    steps,
    uses,
)

RENDER_BUNDLE = ".github/actions/render-bundle/action.yml"
USES_RENDER_BUNDLE = "$/.github/actions/render-bundle"
# The image digests each rendering job settled, and the step output that says `contexts` did.
DIGESTS = {
    "contexts": "contexts/image-digests.json",
    "render": "digests/image-digests.json",
}
REUSE = "ci_images.py reuse contexts"
KNOWN = "promote.py known-digests"
BUNDLED = "steps.reuse.outputs.bundled"
# `publish`, and `promote` beside it, run on a skipped `render` only when `contexts` itself
# handed the bundle on.
PUBLISH_SOURCE = (
    "needs.contexts.result == 'success' && "
    "(needs.contexts.outputs.bundled == 'true' || needs.render.result == 'success')"
)
OWN_BUNDLE = '--published-by "$GITHUB_RUN_ID"'
NEEDS_A_BUILD = "needs.contexts.outputs.bundled != 'true'"

CENSUS = "promote.py check-bundle out --against-prod"
PIN_FLAG = '--image-digests "$IMAGE_DIGESTS" '
PINNED = f"cluster {PIN_FLAG}--out out"
# The bundle records every image's digest for the next run, so both branches pass --all-images.
SHARED_ONLY = f"homelab_render.py {PINNED} --shared-only --all-images"
ALL_IMAGES = f'homelab_render.py {PINNED} --all-images "${{roles[@]}}"'
NO_TAG_BRANCH = f"""if [ -z "$listed" ]; then
  uv run python scripts/renderer/{SHARED_ONLY}
else
"""
# The render-bundle steps that must pass before `out/` is scanned and handed on.
CHECKS = {"check-bundle": CENSUS, "ciphertext": "secret.py check"}


def bundle_row(**rows) -> dict:
    """The arguments every row over the render-bundle action shares."""
    return {
        "files": lambda: tracked(RENDER_BUNDLE),
        "must_find": frozenset({RENDER_BUNDLE}),
        "green": (Subject(RENDER_BUNDLE),),
        **rows,
    }


def _render(action: Workflow) -> dict:
    """The action's `runs`, which holds its steps as a job does."""
    return action.get("runs") or {}


def _run(wf: Workflow, step_id: str) -> str:
    render = _render(wf)
    index = step_index(render, step_id)
    return "" if index is None else str(steps(render)[index].get("run", ""))


def build_script(wf: Workflow) -> str:
    return _run(wf, "build")


def check_order_problems(wf: Workflow) -> list[str]:
    render = _render(wf)
    build, scan = step_index(render, "build"), step_index(render, "gitleaks")
    upload = next(
        (i for i, s in enumerate(steps(render)) if uses(s, "actions/upload-artifact")),
        None,
    )
    if build is None or scan is None or upload is None:
        return ["render: has no `build` step, no `gitleaks` step or no upload"]
    found = []
    if scan > upload:
        found.append("render: hands out/ on before gitleaks runs")
    for step_id, command in CHECKS.items():
        at = step_index(render, step_id)
        if at is None or command not in _run(wf, step_id):
            found.append(f"render: runs no `{command}` step with id `{step_id}`")
        elif not build < at < scan:
            found.append(f"render: runs {step_id} outside the build and gitleaks")
    return found


def branch_problems(wf: Workflow) -> list[str]:
    return [
        f"render: the build step does not hold `{command}`"
        for command in (NO_TAG_BRANCH, ALL_IMAGES)
        if command not in build_script(wf)
    ]


def bundle_source_problems(wf: Workflow) -> list[str]:
    """What lets a promotion publish no bundle, two bundles, or one with an unsettled image."""
    contexts = job(wf, "contexts")
    found = []
    for name, digests in DIGESTS.items():
        calls = [s for s in steps(job(wf, name)) if s.get("uses") == USES_RENDER_BUNDLE]
        if [s.get("with") for s in calls] != [{"image-digests": digests}]:
            found.append(f"{name}: does not run render-bundle once, with {digests}")
        want = f"${{{{ {BUNDLED} == 'true' }}}}" if name == "contexts" else ""
        if any(condition(s) != want for s in calls):
            found.append(f"{name}: its render-bundle step's `if` is not {want!r}")
    handed = [
        s["with"]["name"]
        for s in steps(job(wf, "render"))
        if uses(s, "actions/download-artifact")
    ]
    if handed != ["image-digests"]:
        found.append(f"render: downloads {handed}, not the digests `images` settled")
    reuse, known = step_index(contexts, "reuse"), step_index(contexts, "known")
    if known is None or KNOWN not in str(steps(contexts)[known].get("run")):
        found.append(f"contexts: runs no `{KNOWN}` step with id `known`")
    if reuse is None or REUSE not in str(steps(contexts)[reuse].get("run")):
        found.append(f"contexts: runs no `{REUSE}` step with id `reuse`")
    elif known is None or known > reuse:
        found.append("contexts: reuses digests before it reads the known ones")
    if (contexts.get("outputs") or {}).get("bundled") != f"${{{{ {BUNDLED} }}}}":
        found.append("contexts: its `bundled` output is not the reuse step's")
    if NEEDS_A_BUILD not in condition(job(wf, "images")):
        found.append(f"images: its `if` lacks {NEEDS_A_BUILD}")
    for name in ("publish", "promote"):
        if job(wf, name).get("needs") != ["contexts", "render"]:
            found.append(f"{name}: does not need both jobs that can hand on the bundle")
        for clause in ("!cancelled()", PUBLISH_SOURCE):
            if clause not in condition(job(wf, name)):
                found.append(f"{name}: its `if` lacks {clause}")
    if OWN_BUNDLE not in str(step_by(wf, "promote", id="decide").get("run")):
        found.append("promote: `decide` does not wait for this run's `publish` job")
    return found


def replace_in_build(old: str, new: str):
    """A mutation that rewrites the build script, and raises when `old` is not in it."""

    def mutate(wf: Workflow) -> None:
        step = steps(_render(wf))[index_of(_render(wf), "build")]
        if old not in step["run"]:
            raise AssertionError(f"the build script holds no {old!r}")
        step["run"] = step["run"].replace(old, new)

    return mutate


def render_bundle_step(wf: Workflow, name: str) -> dict:
    return next(
        s for s in wf["jobs"][name]["steps"] if s.get("uses") == USES_RENDER_BUNDLE
    )


def drop_bundle_step(step_id: str):
    def mutate(action: Workflow) -> None:
        steps(_render(action)).pop(index_of(_render(action), step_id))

    return mutate


def move_step_after(step_id: str, anchor_id: str | None):
    """A mutation that moves the action's `step_id` just after `anchor_id`, or to the end."""

    def mutate(wf: Workflow) -> None:
        render = steps(_render(wf))
        moved = render.pop(index_of(_render(wf), step_id))
        at = len(render) if anchor_id is None else index_of(_render(wf), anchor_id) + 1
        render.insert(at, moved)

    return mutate
