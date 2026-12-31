"""The census row holding CI's cluster-bundle check and scan to promote's render steps."""

from _ci_workflow_rows import ci_row
from _promote_render_workflow import PIN_FLAG, RENDER_BUNDLE, build_script
from _row_table import Census
from _workflow_rows import (
    CI,
    Workflow,
    jobs,
    judge,
    load,
    mutants,
    runs,
    steps,
)

JOB = "flux_roundtrip"
BUNDLE = "bundle"
BUNDLE_SCAN = "bundle-gitleaks"
BUNDLE_CHECK = "bundle-check"
CHECK_COMMAND = "promote.py check-bundle out"
SCAN_ARGS = " dir out "


def _step(wf: Workflow, job: str, step_id: str) -> dict:
    return next((s for s in steps(jobs(wf).get(job, {})) if s.get("id") == step_id), {})


def _scan_args(script: str) -> str:
    """The arguments after the gitleaks binary on the line that scans `out`, or ""."""
    line = next((ln for ln in script.splitlines() if SCAN_ARGS in ln), "")
    return line[line.find(SCAN_ARGS) :].strip()


def _bundle_problems(wf: Workflow) -> list[str]:
    promote = load(RENDER_BUNDLE)
    found = []
    # A pull request pushes no image, so its bundle has no digests to pin.
    if runs(_step(wf, JOB, BUNDLE)) != build_script(promote).replace(PIN_FLAG, ""):
        found.append(f"step `{BUNDLE}` does not run promote's `build` script verbatim")
    want = _scan_args(
        next(runs(s) for s in steps(promote["runs"]) if s.get("id") == "gitleaks")
    )
    got = _scan_args(runs(_step(wf, JOB, BUNDLE_SCAN)))
    if not want:
        found.append("promote's `gitleaks` step has no `dir out` scan line")
    elif got != want:
        found.append(f"step `{BUNDLE_SCAN}` scans with {got!r}, promote with {want!r}")
    if CHECK_COMMAND not in runs(_step(wf, JOB, BUNDLE_CHECK)):
        found.append(f"step `{BUNDLE_CHECK}` does not run `{CHECK_COMMAND}`")
    for step_id in (BUNDLE, BUNDLE_SCAN, BUNDLE_CHECK):
        if "if" in _step(wf, JOB, step_id):
            found.append(f"step `{step_id}` has an `if:`, so it can skip")
    return found


def _edit_run(step_id: str, old: str, new: str):
    def mutate(wf: Workflow) -> None:
        step = _step(wf, JOB, step_id)
        step["run"] = runs(step).replace(old, new)

    return mutate


BUNDLE_SCAN_MATCHES_PROMOTE = Census(
    **ci_row(
        name="ci-bundle-scan-matches-promote",
        reason=(
            "A bundle that promote's census refuses, or a secret in it, stops every promotion "
            "after the merge. The renderer drops YAML comments, so a template line's `# gitleaks:allow` passes the "
            "prek hook and trips promote's bundle scan after the merge. `flux_roundtrip` "
            "scans the same bundle on every PR, and it catches that line only while both steps "
            "run unconditionally, render with promote's build script and scan with promote's "
            "gitleaks arguments."
        ),
        offence=judge(_bundle_problems),
        red=mutants(
            CI,
            a_render_without_the_published_tags=_edit_run(
                BUNDLE, '"${roles[@]}"', "--shared-only"
            ),
            a_scan_with_another_config=_edit_run(
                BUNDLE_SCAN, "--config .gitleaks.toml", "--config other.toml"
            ),
            a_scan_of_another_tree=_edit_run(
                BUNDLE_SCAN, " dir out ", " dir out/cluster "
            ),
            a_gated_scan=lambda wf: _step(wf, JOB, BUNDLE_SCAN).update(
                {"if": "github.event_name == 'workflow_dispatch'"}
            ),
            no_check_step=lambda wf: steps(jobs(wf)[JOB]).remove(
                _step(wf, JOB, BUNDLE_CHECK)
            ),
            no_scan_step=lambda wf: steps(jobs(wf)[JOB]).remove(
                _step(wf, JOB, BUNDLE_SCAN)
            ),
        ),
    )
)
