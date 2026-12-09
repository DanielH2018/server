"""What the `next` grant reads and writes beside the line: the holder's tip and the jobs in flight.

The landing that holds the turn publishes the commit its CI run tests, with the PRs whose
merges make that commit's tree. Once every one of them has merged, and nothing else has,
master's tip holds that tree. The one landing that holds the `next` grant stacks its batch
on that commit and starts its run before the turn frees (`batch_ahead.start_ahead`).
`queue_machine.schedule` decides who is granted, and the lock named `LOCK_NAME`, beside the
turn's, admits one landing.

A holder publishes no commit when it takes the turn, and again when it gives the turn up, so
a record a dead holder left names a commit only until the next holder takes the turn. A run
stacked on such a commit is never merged on: its landing keeps the run only while master's
tip holds the tree it was stacked on (`queue_state.Keep`).

A holder whose batch's run is red publishes `RED` until it publishes the commit its own run
tests, which it may never do. The landing that holds the grant drops a run stacked on that
batch on either record (`batch_ahead.start_ahead`), so its runners free before its turn.

The grant is not a safety gate, and neither is the record. A landing that can read neither
waits for the turn as it did before.
"""

import re
from dataclasses import dataclass
from datetime import datetime

from deploy_tools.land_lib import line
from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.landing import Landing
from deploy_tools.land_lib.outcome import say
from lib.json_types import JsonObject, as_object_list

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
        red: Whether this is `RED`, which names no commit and no PR.
    """

    sha: str
    prs: tuple[str, ...]
    red: bool = False


# The holder's batch's run is red, and the holder tests no commit of its own yet.
RED = Tip("", (), red=True)
# The word the record holds in place of a commit for `RED`.
_RED_WORD = "red"


def publish(ln: Landing, the_line: line.Line, tip: Tip | None) -> None:
    """Write `tip` as the commit `ln`'s landing tests while it holds the turn; None for none.

    A line that cannot be written is said and changes nothing else: no landing stacks on a
    record it cannot read. A written commit is what the landing's next line into Testing
    names as published (`Transitions.published`).
    """
    if tip is None:
        words = (line.NO_HEAD,)
    elif tip.red:
        words = (_RED_WORD,)
    else:
        words = (tip.sha, *tip.prs)
    try:
        the_line("publish", ln.opts.pr, *words)
    except (OSError, ValueError) as exc:
        say(f"could not write the landing turn's tip beside the line ({exc})")
        return
    ln.transitions.published = tip is not None and not tip.red


def read(the_line: line.Line) -> Tip | None:
    """The commit the turn's holder published, `RED`, or None when it published neither.

    Raises:
        OSError: The line cannot be read.
    """
    _, *words = the_line("tip").split() or [""]
    if words == [_RED_WORD]:
        return RED
    if not words or not _COMMIT.fullmatch(words[0]):
        return None
    prs = tuple(words[1:])
    if not prs or not all(pr.isascii() and pr.isdigit() for pr in prs):
        return None
    return Tip(words[0], prs)


def _runs(ln: Landing, query: str) -> list[JsonObject]:
    got = ln.tools.gh_json(
        "api",
        f"repos/{{owner}}/{{repo}}/actions/runs?{query}&per_page=100",
        "--jq",
        "[.workflow_runs[] | {id, started: .run_started_at}]",
    )
    return as_object_list(got, "gh api actions/runs")


def jobs_in_flight(ln: Landing, the_line: line.Line, tip: Tip) -> int:
    """The CI jobs to count as queued or running in this repository, in every workflow.

    It writes the count beside the line, where `land.sh --status` reads it for the deploy UI
    with no GitHub call of its own. A line that cannot be written is said and changes nothing
    else.

    GitHub lists a job only once its run has created it, so the count is
    `queue_machine.run_jobs` of each live run: a run that may still create jobs counts as
    one run's peak. The run that tests `tip` counts as a peak too while GitHub lists no run
    for that commit, because the holder publishes the tip as it opens the pull request.

    It reads the runs of the tip's commit, then the runs that are queued or in progress,
    then each live run's jobs: three calls and one more for each live run.

    Raises:
        subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError: GitHub did not
            answer, or answered with something that is not a list of runs or a count.
    """
    jobs = 0 if _runs(ln, f"head_sha={tip.sha}") else queue_machine.run_jobs(0, 0)
    now = ln.tools.now()
    for status in _LIVE:
        for run in _runs(ln, f"status={status}"):
            unfinished = ln.tools.gh_json(
                "api",
                f"repos/{{owner}}/{{repo}}/actions/runs/{run['id']}/jobs?per_page=100",
                "--jq",
                '[.jobs[] | select(.status != "completed")] | length',
            )
            if not isinstance(unfinished, int):
                raise ValueError(f"a run's jobs: expected a count, got {unfinished!r}")
            started = datetime.fromisoformat(str(run["started"])).timestamp()
            jobs += queue_machine.run_jobs(now - started, unfinished)
    try:
        the_line("jobs", str(jobs))
    except (OSError, ValueError) as exc:
        say(f"could not write the CI jobs in flight beside the line ({exc})")
    return jobs
