"""What the promote workflow's bundle, schedule and uv rows read: constants, judges and mutations.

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
NO_TAG = 'if [ -z "$listed" ]; then'
CIPHERTEXT = "cluster_vars.py check --ciphertext-only"

SCHEDULED = "github.event_name == 'schedule'"
SCHEDULED_PROMOTE = f"({SCHEDULED} && needs.publish.result == 'skipped')"
# A status-check function in an `if` replaces the implicit success(); only !cancelled() is accepted,
# as always() would also move `prod` on a cancelled run.
STATUS_CHECK = "!cancelled()"
# `tag` reads `promote`'s result itself, because the skipped publish is its ancestor too.
TAG_RESULT = (STATUS_CHECK, "needs.promote.result == 'success'")
AFTER_PROMOTE = ("tag", "verify", "settle", "post")
# `decide` reads the window in `promote`, and the jobs after it act on its verdict.
WINDOW_JOBS = frozenset(
    {"contexts", "images", "render", "publish", "promote", *AFTER_PROMOTE}
)
RESET_JOBS = ("reset-check", "reset-move")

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


def no_tag_branch(script: str) -> list[str]:
    """The stripped lines of the build script's no-tag branch, up to its `else`."""
    _, found, rest = script.partition(NO_TAG)
    lines = []
    for line in rest.splitlines() if found else []:
        if line.strip() in ("else", "fi"):
            break
        lines.append(line.strip())
    return lines


def bundle_step_problems(step_id: str, command: str):
    """A judge: render runs `command` in the step `step_id`, between the build and gitleaks."""

    def rule(wf: Workflow) -> list[str]:
        render = _render(wf)
        position, build, scan = (
            step_index(render, name) for name in (step_id, "build", "gitleaks")
        )
        if command not in _run(wf, step_id):
            return [f"render: runs no `{command}` step with id `{step_id}`"]
        if position is None or build is None or scan is None:
            return [f"render: has no step with id `{step_id}`, `build` or `gitleaks`"]
        if not build < position < scan:
            return [
                f"render: does not run {step_id} after the build and before gitleaks"
            ]
        return []

    return rule


def upload_problems(wf: Workflow) -> list[str]:
    render = _render(wf)
    upload = next(
        (i for i, s in enumerate(steps(render)) if uses(s, "actions/upload-artifact")),
        None,
    )
    if upload is None:
        return ["render: hands out/ on to no job"]
    checks = (
        step_index(render, name) for name in ("check-bundle", "ciphertext", "gitleaks")
    )
    if any(i is None or i > upload for i in checks):
        return [
            "render: hands out/ on before check-bundle, the ciphertext check or gitleaks runs"
        ]
    return []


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
    reuse, known = step_index(contexts, "reuse"), step_index(contexts, "known")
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


def stub_mode_problems(wf: Workflow) -> list[str]:
    if "--secret-stubs" in build_script(wf):
        return ["render: the build step passes --secret-stubs, a stub-mode render"]
    return []


def history_problems(wf: Workflow) -> list[str]:
    depths = [
        (s.get("with") or {}).get("fetch-depth")
        for s in steps(job(wf, "promote"))
        if uses(s, "actions/checkout")
    ]
    if depths != [0]:
        return [
            "promote: does not fetch the history decide reads trailers from "
            f"(fetch-depth {depths})"
        ]
    return []


def no_tag_branch_problems(wf: Workflow) -> list[str]:
    if f"uv run python scripts/renderer/{SHARED_ONLY}" not in no_tag_branch(
        build_script(wf)
    ):
        return [f"render: the build step's no-tag branch does not run `{SHARED_ONLY}`"]
    return []


def tag_branch_problems(wf: Workflow) -> list[str]:
    if ALL_IMAGES not in build_script(wf):
        return [f"render: the build step's tag branch does not run `{ALL_IMAGES}`"]
    return []


def signed_digest_problems(wf: Workflow) -> list[str]:
    """Whether the digests `render` pins come from a signed bundle through `images`."""
    contexts = job(wf, "contexts")
    login = next(
        (i for i, s in enumerate(steps(contexts)) if "ghcr_login" in str(s.get("run"))),
        None,
    )
    known = step_index(contexts, "known")
    if known is None or "promote.py known-digests" not in str(
        steps(contexts)[known].get("run")
    ):
        return ["contexts: runs no `promote.py known-digests` step with id `known`"]
    found = []
    if login is None or login > known:
        found.append("contexts: reads the known digests before it logs in for cosign")
    handed = [
        s["with"]["name"]
        for s in steps(job(wf, "render"))
        if uses(s, "actions/download-artifact")
    ]
    if handed != ["image-digests"]:
        found.append(f"render: downloads {handed}, not the digests `images` settled")
    return found


def window_end_promote_problems(wf: Workflow) -> list[str]:
    cond = condition(job(wf, "promote"))
    found = []
    if SCHEDULED_PROMOTE not in cond:
        found.append(f"promote: its `if` lacks {SCHEDULED_PROMOTE}")
    if STATUS_CHECK not in cond:
        found.append(
            f"promote: its `if` lacks {STATUS_CHECK}, so the scheduled run skips it"
        )
    return found


def window_end_tag_problems(wf: Workflow) -> list[str]:
    return [
        f"tag: its `if` lacks {guard}, so the scheduled run skips it"
        for guard in TAG_RESULT
        if guard not in condition(job(wf, "tag"))
    ]


def after_promote_problems(wf: Workflow) -> list[str]:
    return [
        f"{name}: its `if` lacks {SCHEDULED}"
        for name in AFTER_PROMOTE
        if SCHEDULED not in condition(job(wf, name))
    ]


def render_schedule_problems(wf: Workflow) -> list[str]:
    return [
        f"{name}: runs on the schedule, so it publishes an unchecked tip"
        for name in DIGESTS
        if SCHEDULED in condition(job(wf, name))
    ]


def _ancestors(wf: Workflow, name: str) -> set[str]:
    needs = job(wf, name).get("needs") or []
    direct = {needs} if isinstance(needs, str) else set(needs)
    return direct.union(*(_ancestors(wf, n) for n in direct))


def reset_window_problems(wf: Workflow) -> list[str]:
    found = []
    for name in RESET_JOBS:
        if name not in jobs(wf):
            found.append(f"{name}: the job is missing")
        elif crossed := sorted(_ancestors(wf, name) & WINDOW_JOBS):
            found.append(f"{name}: needs {crossed}, which read the reboot window")
    return found


def uv_env_problems(wf: Workflow) -> list[str]:
    env = wf.get("env") or {}
    found = []
    if env.get("UV_NO_DEV") != "1":
        found.append(
            "the workflow env does not set UV_NO_DEV, so `uv run` installs the dev group"
        )
    if env.get("UV_NO_GROUP") != "lint":
        found.append(
            "the workflow env does not set UV_NO_GROUP=lint, so `uv run` installs the lint "
            "group"
        )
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


def replace_in_condition(name: str, old: str, new: str):
    def mutate(wf: Workflow) -> None:
        wf["jobs"][name]["if"] = wf["jobs"][name]["if"].replace(old, new)

    return mutate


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


def shared_only_in_the_tag_branch(wf: Workflow) -> None:
    """`--shared-only` stays in the script, on the line that publishes tags."""
    replace_in_build(
        'out --all-images "${roles[@]}"', 'out --shared-only "${roles[@]}"'
    )(wf)
    replace_in_build(f"{PINNED} --shared-only --all-images\n", f"{PINNED} --role x\n")(
        wf
    )


def shared_only_line_outside_the_no_tag_branch(where: str):
    """The exact no-tag command line stays in the script, but `where` holds it."""
    literal = f"uv run python scripts/renderer/{SHARED_ONLY}"

    def mutate(wf: Workflow) -> None:
        replace_in_build(
            f"{PINNED} --shared-only --all-images\n",
            f"{PINNED} --role x\n",
        )(wf)
        if where == "else":
            replace_in_build(
                'out --all-images "${roles[@]}"\n',
                f'out --all-images "${{roles[@]}}"\n{literal}\n',
            )(wf)
        else:
            replace_in_build("\nfi", f"\nfi\n{literal}")(wf)

    return mutate


def shallow_promote(wf: Workflow) -> None:
    for step in wf["jobs"]["promote"]["steps"]:
        if uses(step, "actions/checkout"):
            step["with"]["fetch-depth"] = 1
