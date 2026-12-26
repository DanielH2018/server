"""What the promote workflow's bundle and uv rows read: constants, judges and mutations.

`_promote_render_workflow_rows.py` holds the rows. `_promote_workflow.py` holds the jobs,
guards and helpers every promote row module shares.
"""

import re

from _promote_workflow import job
from _row_table import Subject, tracked
from _workflow_rows import (
    Workflow,
    condition,
    index_of,
    jobs,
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
# `publish` runs on a skipped `render` only when `contexts` itself handed the bundle on.
PUBLISH_SOURCE = (
    "!cancelled() && needs.contexts.result == 'success' && "
    "(needs.contexts.outputs.bundled == 'true' || needs.render.result == 'success')"
)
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


DEV_GROUP_FLAG = re.compile(
    r"\buv (?:run|sync)\b[^\n]*--(?:dev|only-dev|group|all-groups)\b"
)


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
    contexts, publish = job(wf, "contexts"), job(wf, "publish")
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
    if publish.get("needs") != ["contexts", "render"]:
        found.append("publish: does not need both jobs that can hand on the bundle")
    if PUBLISH_SOURCE not in condition(publish):
        found.append(f"publish: its `if` lacks {PUBLISH_SOURCE}")
    return found


def uv_override_problems(wf: Workflow) -> list[str]:
    return [
        f"{name}: overrides {var}"
        for name, node in jobs(wf).items()
        for scope in [node, *steps(node)]
        for var in ("UV_NO_DEV", "UV_NO_GROUP")
        if var in (scope.get("env") or {})
    ]


def uv_group_flag_problems(wf: Workflow) -> list[str]:
    return [
        f"{name}: a `uv` call asks for a dependency group"
        for name, node in (jobs(wf) or {"render-bundle": _render(wf)}).items()
        for scope in [node, *steps(node)]
        if DEV_GROUP_FLAG.search(str(scope.get("run", "")))
    ]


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
