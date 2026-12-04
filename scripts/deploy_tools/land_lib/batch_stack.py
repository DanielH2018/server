"""A batch's CI run: stack the drafts on a branch, open its pull request, wait for its verdict.

`_open` stacks the holder's draft and each member on a commit, as `queue/<PR>`, and opens
the pull request whose CI run tests them together. `_test` waits for that run inside the
turn and settles the batch by its verdict. `batch.form` runs them for a landing that holds the
turn, and `batch_ahead` runs them for one that waits under the `next` grant. `batch` owns
the label and the merges that follow a green run.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from deploy_tools.land_lib import batch_github as hub
from deploy_tools.land_lib import line, next_grant, turn
from deploy_tools.land_lib.batch_members import CONFLICTS_WITH_MASTER, Member, answer
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.landing import BRANCH, Landing
from deploy_tools.land_lib.outcome import say


@dataclass
class Run:
    """A batch's CI run: the branch it tests, and the wait on it so far.

    Attributes:
        tip: The branch's tip, which the run tests.
        members: The drafts the branch stacks behind the holder's own.
        started: When the landing opened the batch's pull request, which starts the run, in
            epoch seconds.
        on: For a run started under the `next` grant, the commit the branch was created
            on. "" for a run stacked on master's tip.
        on_tree: The tree of `on`, or "".
        waited: The seconds the holder has waited on the run inside its turn.
    """

    branch: str
    tip: str
    members: list[Member]
    started: float
    on: str = ""
    on_tree: str = ""
    waited: int = 0


# Why a holder stops its batch once its own rate-limit wait could not take the turn back.
_TURN_LOST = "this landing could not take the landing turn back after a rate-limit wait"


def _named(numbers: Sequence[str]) -> str:
    return " ".join(f"#{number}" for number in numbers)


def members_line(numbers: Sequence[str]) -> str:
    """The line of the batch PR's body that names its PRs, as the batch's gate reads it."""
    return f"Members: {_named(numbers)}"


def stacked_on_line(numbers: Sequence[str]) -> str:
    """The line of the batch PR's body that names the PRs of the batch it is stacked on."""
    return f"Stacked on: {_named(numbers)}"


def _stack(
    ln: Landing,
    branch: str,
    base: str,
    head: str,
    members: list[Member],
    on_master: bool,
) -> str:
    """Build `branch`: the commit `base`, then `head`, then each member that merges.

    A member that conflicts with the PRs before it is removed from `members` and said.

    Args:
        on_master: Whether `base` is master's tip. A member that does not merge onto it by
            itself then conflicts with master, and its place is answered `conflict`.

    Returns:
        The branch's tip, or "" when the holder's own head does not merge.
    """
    # An earlier landing of this PR may have left its branch behind.
    hub.drop_branch(ln, branch, may_be_gone=True)
    hub.api(ln, "POST", "git/refs", f"ref=refs/heads/{branch}", f"sha={base}")
    tip = hub.merge_into(ln, branch, head, ln.direct_merge_subject)
    if not tip:
        return ""
    for member in list(members):
        merged = hub.merge_into(ln, branch, member.head, member.ln.direct_merge_subject)
        if merged:
            tip = merged
            continue
        members.remove(member)
        pr = member.ln.opts.pr
        if not on_master or hub.merges_onto(ln, f"{branch}-{pr}", base, member.head):
            say(
                f"leaving PR #{pr} out of the batch: it does not merge onto the PRs "
                "stacked before it"
            )
        else:
            say(f"leaving PR #{pr} out of the batch: {CONFLICTS_WITH_MASTER}")
            answer(ln, member, line.Answer(line.CONFLICT))
    return tip


def _open(
    ln: Landing,
    head: str,
    base: str,
    members: list[Member],
    ahead: tuple[str, ...] = (),
) -> Run | None:
    """Stack `head` and `members` on the commit `base`, and open the batch's pull request.

    The pull request starts the batch's run. Its body names the PRs of the batch `ahead`,
    whose tip `base` then is, so the run's gate can stack them first
    (`scripts/dev/tested_tree.py`).

    Returns:
        The run, or None when nothing was opened: the landing's own head does not merge
        onto `base`, or no member is left and `base` is master's tip, where the PR's own
        run tests the same tree. With `ahead` named, None means the head does not merge.
    """
    pr = ln.opts.pr
    branch = f"queue/{pr}"
    tip = _stack(ln, branch, base, head, members, on_master=not ahead)
    if not tip:
        onto = f"the batch of {_named(ahead)}" if ahead else BRANCH
        say(f"no batch: PR #{pr}'s own head does not merge onto {onto}")
    if not tip or not (members or ahead):
        return None
    numbers = [pr, *(member.ln.opts.pr for member in members)]
    body = (
        f"The landing of #{pr} tests these pull requests in one CI run, stacked in this "
        "order. Each one is then squash-merged by itself, once that landing holds the "
        "landing turn, and this pull request is closed unmerged.\n\n"
        f"{members_line(numbers)}\n"
    )
    if ahead:
        body += f"{stacked_on_line(ahead)}\n"
    hub.api(
        ln,
        "POST",
        "pulls",
        f"title=Landing batch: {_named(numbers)}",
        f"head={branch}",
        f"base={BRANCH}",
        f"body={body}",
        jq="{number}",
    )
    return Run(branch, tip, members, ln.tools.now())


def _test(ln: Landing, run: Run, base: str, head: str) -> None:
    """Wait for `run` in the turn, and settle the batch by its verdict.

    The landing publishes the run's tip first, so the landing that holds the `next` grant
    can stack on it. On a green run the landing's `tested_on` and `tested_head` name the
    master commit `base` and the head the batch stacked, its `batch` holds the members, and
    its own PR carries the label for the run its ready flip starts. A run that is not green
    splits the batch.
    """
    pr = ln.opts.pr
    numbers = [pr, *(member.ln.opts.pr for member in run.members)]
    the_line = turn.line_of(ln)
    next_grant.publish(ln, the_line, next_grant.Tip(run.tip, tuple(numbers)))
    say(
        f"testing {_named(numbers)} in one run, stacked on {base[:8]} as {run.branch}",
        at=ln.tools.now(),
    )
    ln.ledger.batch = len(numbers)
    ln.transitions.enter(State.TESTING)
    run.waited, why = hub.await_run(ln, run.tip)
    if why:
        next_grant.publish(ln, the_line, next_grant.RED)
        say(
            f"the batch is not green: {why}; PR #{pr}'s own run says whether "
            "the red PR is its own or one of the others",
            at=ln.tools.now(),
        )
        ln.transitions.enter(State.SPLIT)
        ln.lands_alone, ln.split_members = True, run.members
        for member in run.members:
            answer(ln, member, line.Answer(line.SPLIT))
        return
    hub.label(ln, pr)
    ln.tested_on, ln.tested_head, ln.batch = base, head, run.members
    ln.batch_started = run.started
    say(
        f"the batch is green after {run.waited}s; merging {_named(numbers)} in that order",
        at=ln.tools.now(),
    )
