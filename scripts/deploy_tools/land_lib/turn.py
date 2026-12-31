"""The landing turn: one landing at a time from a PR's CI run to its merge.

A PR's CI run tests the tree of master with the PR merged in. Master's own run after the merge
skips its jobs only when the merge made that same tree (`scripts/dev/tested_tree.py`), so
master must stay where the PR's run found it. A landing that holds the turn starts its PR's
one run on the master of that moment (`merge._start_run`), waits for it and merges, and no
other landing that takes turns merges in between. `docs/deploy/ci/ci-throughput.md` has the
measurements: a merge cost 1.4 pull-request runs and 0.7 full master runs before the turn,
against one run with it.

The turn is an advisory lock on one file in `lock_files.lock_dir()`. Every landing runs on
`LANDING_HOST` (`remote.py`), so one file serves them all. The kernel frees the lock when the
landing's process ends, so a landing that dies gives the turn up.

A landing asks for the turn when it is ready to use it (`merge.await_merge`): before the one
run of a head that has had none, and otherwise once its head is green. It never holds the
turn while a run that started before it finishes, nor through a rate-limit wait: it gives the
turn back for the wait's length and asks for it again before it goes on
(`Landing.without_turn`). It asks again with the ticket it first took, so it keeps its order.
A draft that has not been marked ready also asks again with its head, so a holder can still
stack it.

The turn is served first come, first served. Every landing that waits stands in the line
beside the lock (`line.py`) with its ticket, and tries a free turn only when no fresh place
holds an older one (`core/queue_machine.py`'s `schedule`). A waiter that dies stops deferring
others once its place goes stale, after `line.FRESH_S`. The `flock` stays the only mutual
exclusion: no lock guards the tickets.

A landing that waits with a draft names the draft's head in its place, so the landing that
holds the turn can test that head with its own. A landing whose place reads `merged` stops
waiting: the holder merged its PR. One whose place reads `alone` stands on with no head and
waits for the turn: a batch that tested its PR was not green and the holder's own run was not
red, and it forms no batch of its own (`batch.py`). One whose place reads `split` waits on in
the line until the holder's own run settles it, and lands alone if it takes the turn first.

The turn is not a safety gate. A landing that cannot take it within `merge_timeout`, or
cannot open its file, goes on without it and merges as a landing without the turn does.

Every landing that merges its PR directly takes the turn. A merge made outside `land.sh` can
still move master under the holder.

A holder whose landing code lags master forms no batch (`batch_members.choose`). It hands
the turn to a landing of the same PR from a fresh checkout of origin/master instead
(`HandOver`). The new landing inherits the locked descriptor through `fresh.TURN_FD_ENV`, so
no other landing takes the turn in between. From then on the turn ends with the new landing,
not with the one that handed it over. A landing that took a turn over never hands it on.
"""

import contextlib
import fcntl
import os
from collections.abc import Callable, Generator
from pathlib import Path
from typing import NoReturn

from deploy_tools.land_lib import lane, line
from deploy_tools.land_lib.core import queue_machine, queue_state
from deploy_tools.land_lib.fresh import TURN_FD_ENV
from deploy_tools.land_lib.landing import Landing
from deploy_tools.land_lib.lock_files import lock_dir
from deploy_tools.land_lib.outcome import Verdict, say
from deploy_tools.land_lib.core.landing_state import State
from lib.flock import lock_file
from lib.progress import OnChange

LOCK_NAME = "homelab-land-turn.lock"


class LocalTurn:
    """The turn held as a lock on its file; calling it gives the turn up.

    Attributes:
        fd: The locked descriptor. A child process that inherits it holds the same lock.
    """

    def __init__(self, fd: int) -> None:
        self.fd = fd

    def __call__(self) -> None:
        # Unlocks before closing: the landing that handed this turn over keeps its copy open.
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


class HandOver(Exception):
    """A turn this landing passes to a landing of its PR from a fresh checkout.

    Attributes:
        fd: The turn's locked descriptor, for the new landing to inherit.
    """

    def __init__(self, fd: int, why: str) -> None:
        super().__init__(why)
        self.fd = fd


def try_take(path: Path | None = None) -> LocalTurn | None:
    """Take the turn without waiting; `path` is its lock file, which a test may move.

    Returns:
        The call that gives the turn up, or None while another landing holds it.

    Raises:
        OSError: The lock file can be neither opened nor created.
    """
    fd = lock_file(str(path or lock_dir() / LOCK_NAME))
    return None if fd is None else LocalTurn(fd)


def _adopt() -> LocalTurn | None:
    """The turn a landing handed to this one (`HandOver`), or None when none was."""
    fd = os.environ.pop(TURN_FD_ENV, "")
    if not fd:
        return None
    try:
        fcntl.flock(int(fd), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, ValueError) as exc:
        say(f"could not take over the landing turn handed to this landing ({exc})")
        return None
    say("took over the landing turn from the landing that handed it to this checkout")
    return LocalTurn(int(fd))


def line_of(ln: Landing) -> line.Line:
    """The line for the turn, as `ln`'s landing reaches it."""
    return ln.tools.line or line.here()


def _conflicts(ln: Landing) -> NoReturn:
    ln.die(
        f"the landing that holds the turn found PR #{ln.opts.pr}'s head conflicts with "
        "master — rebase it, push, then re-run this",
        1,
        Verdict.MERGE_CONFLICT,
    )


def _merged_by_holder(ln: Landing, answer: line.Answer) -> None:
    """Record that the holder of the turn merged this landing's PR with its batch."""
    say(f"the landing that holds the turn merged PR #{ln.opts.pr} with its own")
    ln.ledger.batched = answer.batch_s
    ln.transitions.enter(State.MERGED)


def _lands_alone(ln: Landing) -> None:
    say(f"a batch that tested PR #{ln.opts.pr} was not green; it lands alone")
    ln.lands_alone = True


def _wait(
    ln: Landing, place: line.Place, draft: str
) -> tuple[Callable[[], None] | None, int]:
    """Poll for the turn for up to `merge_timeout`, standing in the line at `place`.

    Each poll stands first, which refreshes the place and reads the other tickets, and tries
    the lock only when `queue_machine.schedule` grants the turn. A place whose holder answers
    `alone` stands again with no head. Each poll adds its seconds to `ln.ledger.turn_wait` as
    it passes, so a landing that ends during the wait, or after it, still records the wait.

    Args:
        place: This landing's place, which keeps its ticket from one wait to the next.
        draft: The head of a draft that has had no CI run, or "" for any other head.

    Returns:
        The call that gives the turn up, or None when the landing goes on without it, and the
        seconds the wait took.
    """
    o = ln.opts
    try_turn = ln.tools.try_turn or try_take
    waiting = OnChange(say)
    waited = 0
    before = ln.ledger.turn_wait = ln.ledger.turn_wait or 0
    ln.transitions.enter(State.QUEUED, draft=bool(draft))
    try:
        while True:
            answer, others = place.stand(draft)
            if answer.word == line.MERGED:
                _merged_by_holder(ln, answer)
                return None, waited
            if answer.word == line.CONFLICT:
                _conflicts(ln)
            if answer.word == line.ALONE:
                _lands_alone(ln)
                draft = ""
                _, others = place.stand(draft)
            me = place.at(draft)
            first = queue_machine.schedule(
                queue_state.QueueState(me, queue_state.Asks.TURN, tuple(others))
            )
            try:
                release = try_turn() if first else None
            except OSError as exc:
                say(
                    f"could not open the landing turn's lock ({exc}); going on without a "
                    "turn"
                )
                ln.transitions.enter(State.NO_TURN)
                return None, waited
            if release:
                # The holder may have answered after this poll's stand, and frees the turn
                # just after writing `merged`.
                answer = place.answer()
                if answer.word in (line.MERGED, line.CONFLICT):
                    release()
                    if answer.word == line.CONFLICT:
                        _conflicts(ln)
                    _merged_by_holder(ln, answer)
                    return None, waited
                # `split`: the batch's holder stepped out of the turn before its own run decided.
                if answer.word in (line.ALONE, line.SPLIT):
                    _lands_alone(ln)
                say(f"took the landing turn after {waited}s", at=ln.tools.now())
                ln.transitions.enter(State.HOLDING)
                return release, waited
            if waited >= o.merge_timeout:
                say(
                    f"waited {waited}s for the landing turn, reaching "
                    f"merge_timeout={o.merge_timeout}s; going on without a turn"
                )
                ln.transitions.enter(State.NO_TURN)
                return None, waited
            waiting(
                "waiting for the landing turn: "
                + (
                    "another landing is between its CI run and its merge"
                    if first
                    else "a landing that ranks before this one in the line goes first"
                )
                + " (`probe.py landing` lists the landings in flight)"
            )
            ln.tools.sleep(o.turn_poll)
            waited += o.turn_poll
            ln.ledger.turn_wait = before + waited
    finally:
        place.leave()


@contextlib.contextmanager
def held(ln: Landing) -> Generator[Callable[[str], tuple[bool, int]]]:
    """Offer the landing turn to the merge wait, and give it up however that wait ends.

    Yields:
        The call that takes the turn. Its argument is the head of a draft that has had no CI
        run, which stands in the line during the wait, or "" for any other head. It waits for
        up to `merge_timeout` and returns whether this landing holds the turn and the seconds
        that call waited. It asks once: a later call answers at once with what the first one
        got, until `ln.give_back_turn` gives the turn up and the next call asks again.
        `ln.give_back_turn` and `ln.step_out_of_turn` are set only while this landing holds
        the turn. A step out of the turn asks again with `ln.line_head`, so a draft keeps its
        head in the line, unless the landing lands alone. Every ask writes the ticket the
        first one took, so the landing keeps its order through every wait out of the turn.

    Raises:
        HandOver: from `ln.hand_over_turn`, which leaves the turn locked for the caller.
    """
    release: Callable[[], None] | None = _adopt()
    asked = adopted = release is not None
    place = line.Place(line_of(ln), ln.opts.pr, say, lambda: lane.bulk(ln))

    def offer() -> None:
        ln.give_back_turn, ln.step_out_of_turn = (
            (give_back, step_out) if release else (None, None)
        )

    def take(draft: str) -> tuple[bool, int]:
        nonlocal release, asked
        ln.line_head = draft
        if asked:
            return release is not None, 0
        asked = True
        release, waited = _wait(ln, place, draft)
        offer()
        return release is not None, waited

    def give_back() -> None:
        nonlocal release, asked
        if release:
            release()
        release, asked = None, False
        offer()

    def step_out[T](wait: Callable[[], T], reason: str) -> T:
        give_back()
        say(f"gave the landing turn back {reason}", at=ln.tools.now())
        ln.transitions.enter(State.YIELDED, reason)
        got = wait()
        take("" if ln.lands_alone else ln.line_head)
        ln.turn_interrupted = True
        return got

    def hand_over(why: str) -> None:
        if adopted or ln.opts.policy_active or not isinstance(release, LocalTurn):
            return
        raise HandOver(release.fd, why)

    offer()
    ln.hand_over_turn = hand_over
    try:
        yield take
    except HandOver:
        release = None
        raise
    finally:
        ln.give_back_turn = ln.step_out_of_turn = ln.hand_over_turn = None
        if release:
            release()
