"""The CI workflow's full sweep and its package-root scans, as census rows.

`test_census_rows_workflows.py` runs `SWEEP_ROWS`. Each row's red half is the real file with
one property broken.
"""

import itertools
import shlex
import tomllib
from collections import Counter
from collections.abc import Callable

from _ci_workflow_rows import ci_row
from _helpers import REPO
from _row_table import Census
from _workflow_rows import CI, Workflow, jobs, judge, mutants, runs, steps

BUILD_JOB = "host_packages_build"
GATE = "steps.render.outputs.changed"
FIRST_SCAN = "Scan the named package roots for secrets"
SECOND_SCAN = "Check the named package roots' placeholders against their SOPS keys"
SCANS = {
    FIRST_SCAN: "scan-roots",
    SECOND_SCAN: "placeholders",
}
FULL_SWEEP = "Run hooks (full sweep)"
HOOKS_JOB = "hooks"
LEG_SELECTION = "${{ matrix.hooks }}"


def _named_steps(wf: Workflow, name: str) -> list[dict]:
    return [s for job in jobs(wf).values() for s in steps(job) if s.get("name") == name]


def _scan_problems(wf: Workflow) -> list[str]:
    job = steps(jobs(wf).get(BUILD_JOB, {}))
    names = [step.get("name") for step in job]
    ids = [step.get("id") for step in job]
    if "render" not in ids:
        return ["the job has no step with id `render`"]
    render = ids.index("render")
    gated = [i for i, step in enumerate(job) if GATE in str(step.get("if", ""))]
    found = []
    for name, command in SCANS.items():
        if name not in names:
            found.append(f"no step is named {name!r}")
            continue
        index = names.index(name)
        if index < render:
            found.append(f"{name!r} runs before the render")
        if "if" in job[index]:
            found.append(f"{name!r} has an `if:`, so it can skip")
        if gated and index > gated[0]:
            found.append(f"{name!r} comes after a step gated on {GATE}")
        if command not in runs(job[index]):
            found.append(f"{name!r} does not run `{command}`")
    return found


def _skips(tokens: list[str]) -> set[str]:
    return {after for flag, after in itertools.pairwise(tokens) if flag == "--skip"}


def _leg_hooks(selection: str, ids: list[str]) -> set[str]:
    """The ids `prek run <selection>` runs: the ids it names, or every id, less its skips."""
    tokens = shlex.split(selection)
    skipped = _skips(tokens)
    named = {
        token
        for before, token in itertools.pairwise(["", *tokens])
        if not token.startswith("-") and before != "--skip"
    }
    return (named or set(ids)) - skipped


def _hooks_leg_problems(wf: Workflow) -> list[str]:
    job = jobs(wf).get(HOOKS_JOB, {})
    sweep = next((s for s in steps(job) if s.get("name") == FULL_SWEEP), None)
    if sweep is None:
        return [f"the {HOOKS_JOB} job has no step {FULL_SWEEP!r}"]
    tokens = shlex.split(runs(sweep), comments=True)
    if "$HOOKS" not in tokens or (sweep.get("env") or {}).get("HOOKS") != LEG_SELECTION:
        return [f"{FULL_SWEEP!r} does not run its leg's selection, {LEG_SELECTION}"]
    legs = ((job.get("strategy") or {}).get("matrix") or {}).get("include") or []
    config = tomllib.loads((REPO / "prek.toml").read_text())
    ids = [hook["id"] for repo in config["repos"] for hook in repo.get("hooks", [])]
    counts = Counter(
        hook for leg in legs for hook in _leg_hooks(str(leg.get("hooks", "")), ids)
    )
    return [
        f"hook {hook} runs in {counts[hook]} {HOOKS_JOB} legs, not one"
        for hook in ids
        if hook not in _skips(tokens) and counts[hook] != 1
    ]


def _hooks_legs(wf: Workflow) -> list[dict]:
    return jobs(wf)[HOOKS_JOB]["strategy"]["matrix"]["include"]


def _rename(old: str, new: str) -> Callable[[Workflow], None]:
    def mutate(wf: Workflow) -> None:
        for step in _named_steps(wf, old):
            step["name"] = new

    return mutate


def _edit_step(name: str, fields: dict) -> Callable[[Workflow], None]:
    def mutate(wf: Workflow) -> None:
        for step in _named_steps(wf, name):
            step.update(fields)

    return mutate


def _move_scan(name: str, to: int | None) -> Callable[[Workflow], None]:
    """Move the scan step to index `to`, or to the end of the job when `to` is None."""

    def mutate(wf: Workflow) -> None:
        job = jobs(wf)[BUILD_JOB]["steps"]
        step = job.pop(next(i for i, s in enumerate(job) if s.get("name") == name))
        job.insert(len(job) if to is None else to, step)

    return mutate


SWEEP_ROWS = (
    Census(
        **ci_row(
            name="ci-hooks-legs-run-each-hook-once",
            reason=(
                "The `hooks` job splits the sweep across matrix legs, each running the hooks "
                "its `hooks` value selects. A leg dropped from the matrix, or a selection that "
                "names a hook the other leg also runs, leaves a hook unrun or runs it twice, "
                "and both legs still end green. The static-ratchet hooks the sweep skips for "
                "the `pytest` job are left out of the count."
            ),
            offence=judge(_hooks_leg_problems),
            red=mutants(
                CI,
                a_leg_dropped=lambda wf: _hooks_legs(wf).pop(0),
                a_leg_that_runs_every_hook=lambda wf: _hooks_legs(wf)[1].update(
                    hooks=""
                ),
                a_sweep_that_ignores_its_leg=_edit_step(
                    FULL_SWEEP, {"env": {"RENDER_TEMPLATES_SKIP": "k8s"}}
                ),
            ),
        )
    ),
    Census(
        **ci_row(
            name="host-package-scans-run-on-every-pr",
            reason=(
                "`host_packages_build`'s later steps stand down when no rendered tree differs. "
                "The gitleaks scan and the placeholder check read the head render's package "
                "roots, and a PR that changes only `.gitleaks.toml` or the gitleaks pin renders "
                "nothing differently, so a scan behind that gate skips on exactly the PRs that "
                "change what it enforces (H4.1c). Each scan sits after the render step, carries "
                "no `if:`, and comes before the first step that tests the render's `changed` "
                "output."
            ),
            offence=judge(_scan_problems),
            red=mutants(
                CI,
                a_gated_scan=_edit_step(FIRST_SCAN, {"if": f"{GATE} == 'true'"}),
                a_scan_after_the_gate=_move_scan(FIRST_SCAN, None),
                a_scan_before_the_render=_move_scan(SECOND_SCAN, 0),
                a_missing_scan_step=_rename(FIRST_SCAN, "Scan"),
                a_scan_that_runs_another_command=_edit_step(
                    SECOND_SCAN, {"run": "true"}
                ),
            ),
        )
    ),
)
