"""Have the implementer rewrite a PR body that carries a closing keyword `land.sh` would refuse.

`land.sh` refuses a body whose closing keyword is not its own `Closes #N` line
(`closing_refs.refuse_stray`), because GitHub closes the issue it names on merge. An agent writes
one in prose ("this PR fixes #N", "the two fixes #N proposes") despite the brief's rule, and a
refusal at the landing ends the batch `needs input:`. This step reads the body with the same
`stray_closing_refs` after the fix rounds, on every host, and resumes the implementer once to
rewrite it, while the session still holds the PR's context.

The second read is the gate, not the agent's report: a body still stray ends the batch
`needs input:` and nothing lands it. A body that cannot be read holds nothing, since `land.sh`
reads it again before the merge. Commit messages are left to `land.sh`: their remedy is a new
branch, which the pipeline does not cut.
"""

from deploy_tools.land_lib.closing_keywords import stray_closing_refs
from dev.fanout_lib.review.batch_run import BatchRun
from dev.fanout_lib.review.review_prompts import body_fix_prompt

BODY_FIX_PHASE = "body-fix"


def pr_body(pipe: BatchRun) -> str | None:
    """The batch's PR body as GitHub holds it now, or None when the read fails."""
    view = pipe.run(
        ["gh", "pr", "view", pipe.record.pr, "-R", pipe.target.repo,
         "--json", "body", "-q", ".body"],
        None,
    )  # fmt: skip
    return view.stdout.removesuffix("\n") if view.returncode == 0 else None


def _stray(pipe: BatchRun) -> list[str]:
    body = pr_body(pipe)
    return [] if body is None else stray_closing_refs(body)


def stray_refs_hold(pipe: BatchRun) -> str:
    """Rewrite a stray closing keyword in the PR body through the implementer; "" once clean.

    Sets `record.stray_refs` to the lines the first read found.

    Returns:
        The reason the PR may not land, naming each line still stray after the one resume,
        or "" when the body is clean or could not be read.
    """
    record = pipe.record
    stray = record.stray_refs = _stray(pipe)
    if not stray:
        return ""
    if pipe.session:
        pipe._claude(BODY_FIX_PHASE, pipe._resume(), body_fix_prompt(record.pr, stray))
        stray = _stray(pipe)
    if not stray:
        return ""
    return (
        "the PR body carries a closing keyword that is not a `Closes #N` line, which "
        "land.sh refuses: " + "; ".join(stray)
    )
