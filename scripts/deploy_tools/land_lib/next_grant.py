"""What the `next` grant reads and writes beside the line: the holder's tip and the jobs in flight.

The landing that holds the turn publishes the commit its CI run tests, with the PRs whose
merges make that commit's tree. Once every one of them has merged, and nothing else has,
master's tip holds that tree. The one landing that holds the `next` grant stacks its batch
on that commit and starts its run before the turn frees (`batch.start_ahead`).
`queue_machine.schedule` decides who is granted, and the lock named `LOCK_NAME`, beside the
turn's, admits one landing.

A holder publishes no commit when it takes the turn, and again when it gives the turn up, so
a record a dead holder left names a commit only until the next holder takes the turn. A run
stacked on such a commit is never merged on: its landing keeps the run only while master's
tip holds the tree it was stacked on (`queue_state.Keep`).

The grant is not a safety gate, and neither is the record. A landing that can read neither
waits for the turn as it did before.
"""

import re
from dataclasses import dataclass

from deploy_tools.land_lib import line
from deploy_tools.land_lib.landing import Landing
from deploy_tools.land_lib.outcome import say
from lib.json_types import as_list

LOCK_NAME = "homelab-land-next.lock"

_COMMIT = re.compile(r"[0-9a-f]{40}")
# GitHub lists a run under one status, and a run with a job left to finish has one of these.
_LIVE = ("queued", "in_progress")


@dataclass(frozen=True)
class Tip:
    """The commit the turn's holder tests.

    Attributes:
        sha: The commit. Master's tip holds its tree once every PR in `prs` has merged.
        prs: The PRs whose merges make that tree, in the order they merge.
    """

    sha: str
    prs: tuple[str, ...]


def publish(ln: Landing, the_line: line.Line, tip: Tip | None) -> None:
    """Write `tip` as the commit `ln`'s landing tests while it holds the turn; None for none.

    A line that cannot be written is said and changes nothing else: no landing stacks on a
    record it cannot read.
    """
    words = (tip.sha, *tip.prs) if tip else (line.NO_HEAD,)
    try:
        the_line("publish", ln.opts.pr, *words)
    except (OSError, ValueError) as exc:
        say(f"could not write the landing turn's tip beside the line ({exc})")


def read(the_line: line.Line) -> Tip | None:
    """The commit the turn's holder published, or None when it published none.

    Raises:
        OSError: The line cannot be read.
    """
    _, *words = the_line("tip").split() or [""]
    if not words or not _COMMIT.fullmatch(words[0]):
        return None
    prs = tuple(words[1:])
    if not prs or not all(pr.isascii() and pr.isdigit() for pr in prs):
        return None
    return Tip(words[0], prs)


def jobs_in_flight(ln: Landing) -> int:
    """The CI jobs GitHub has queued or running in this repository, in every workflow.

    It lists the runs that are queued or in progress, then counts each one's jobs that have
    not finished: two calls and one more for each run. A job its run has not created yet,
    such as a leg that waits on a build, is not counted.

    Raises:
        subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError: GitHub did not
            answer, or answered with something that is not a list of runs or a count.
    """
    gh_json = ln.tools.gh_json
    jobs = 0
    for status in _LIVE:
        runs = gh_json(
            "api",
            f"repos/{{owner}}/{{repo}}/actions/runs?status={status}&per_page=100",
            "--jq",
            "[.workflow_runs[].id]",
        )
        for run in as_list(runs, "gh api actions/runs"):
            count = gh_json(
                "api",
                f"repos/{{owner}}/{{repo}}/actions/runs/{run}/jobs?per_page=100",
                "--jq",
                '[.jobs[] | select(.status != "completed")] | length',
            )
            if not isinstance(count, int):
                raise ValueError(f"run {run}'s jobs: expected a count, got {count!r}")
            jobs += count
    return jobs
