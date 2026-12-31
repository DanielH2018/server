"""The session milestone jobs follow master's milestone scheme, as a census row."""

from _row_table import Census, Subject, tracked
from _workflow_rows import Workflow, checkouts, jobs, judge, mutants

SESSION_MILESTONE = ".github/workflows/session-milestone.yml"
DEFAULT_BRANCH = "${{ github.event.repository.default_branch }}"


def _checkout_problems(wf: Workflow) -> list[str]:
    return [
        f"job {name} does not check out the default branch"
        for name, job in jobs(wf).items()
        if [(step.get("with") or {}).get("ref") for step in checkouts(job)]
        != [DEFAULT_BRANCH]
    ]


def _drop_the_ref(job: str):
    return lambda wf: checkouts(jobs(wf)[job])[0]["with"].pop("ref")


SESSION_MILESTONE_FOLLOWS_MASTER = Census(
    name="session-milestone-jobs-check-out-master",
    reason=(
        "`findings.py` files issues by master's milestone scheme, and the jobs file pull "
        "requests by the scheme they check out."
    ),
    files=lambda: tracked(SESSION_MILESTONE),
    offence=judge(_checkout_problems),
    red=mutants(
        SESSION_MILESTONE,
        attach_names_no_ref=_drop_the_ref("attach"),
        close_names_no_ref=_drop_the_ref("close"),
    ),
    green=(Subject(SESSION_MILESTONE),),
    must_find=frozenset({SESSION_MILESTONE}),
)
