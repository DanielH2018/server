"""The landing slots: how many landings may poll GitHub between their merge and their verdict.

Every landing polls GitHub on one shared token from its merge to its verdict: master CI, the
promotion, the hosts and the health gate. The slots bound how many do that at once. Before
the merge the landing turn (`turn.py`) is the bound: only the landing that holds it polls its
PR's CI. So a landing takes a slot after its merge and its resolving phase, and holds it to its
verdict. A landing that ends while it resolves, such as a docs-only PR, takes none. A landing whose promotion gates no tag gives its slot up before its
verdict (`Landing.give_up_slot`, `promotion.wait_on_promotion`) and polls on without one, so the
next landing takes it.

A slot is one of `queue_machine.SLOTS` lock files, locked the way the turn is. A landing takes
a free file only while other landings hold fewer than the cap of them (`flock.lock_below`), so a
cap below that count counts every holder. The lock ends with the landing's process, so a landing
that dies frees its slot.

The count drops to 1 while the core quota runs low (`live_limit.low_quota`). It bounds only the
landings that hold a slot: one that gave its slot up keeps polling outside it.

The slots are not a safety gate. A landing waits for one only as long as its two merge budgets
leave, which is what `LAND_DEADLINE` counts before the master CI wait
(`hosts/tests/repo_crons/test_lander_deadlines_cover_the_soak.py`), then goes on without one. A landing
that cannot open the lock files goes on without one at once.

The rules that bar a merge are `queue_machine.schedule`'s. `_ask` reads what `schedule` asks
for, and `refuse_before_merge` ends the landing on the bar it names.
"""

import contextlib
import os
from collections.abc import Callable, Generator, Sequence
from dataclasses import replace

from deploy_tools.land_lib import (
    gh_read,
    live_limit,
    pin_gate,
    transitions,
)
from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_state import (
    Asks,
    Barred,
    Fact,
    Kind,
    Place,
    QueueState,
    Read,
    Rule,
)
from deploy_tools.land_lib.landing import Landing
from deploy_tools.land_lib.lock_files import lock_dir
from deploy_tools.land_lib.outcome import Verdict, say
from lib import flock
from lib.progress import OnChange

SLOT_NAMES = tuple(f"homelab-land-slot-{n}.lock" for n in range(queue_machine.SLOTS))
PIN_ALONE = "it changes the role of a forward-only pin, which CI refuses in a batch"

Release = Callable[[], None]
Locker = Callable[[Sequence[str], int], Release | None]


def try_take(names: Sequence[str], cap: int) -> Release | None:
    """Lock one of the files `names` without waiting, while fewer than `cap` are held.

    Returns:
        The call that frees the file, or None while other landings hold `cap` of them.

    Raises:
        OSError: A lock file can be neither opened nor created.
    """
    directory = lock_dir()
    fd = flock.lock_below([str(directory / name) for name in names], cap)
    return None if fd is None else lambda: os.close(fd)


def lock_of(ln: Landing) -> Locker:
    """The call that locks one of the named files beside the turn's lock, as `ln` reaches them."""
    return ln.tools.try_slot or try_take


def _cap(ln: Landing) -> tuple[int, str]:
    low = live_limit.low_quota(live_limit.github_reads(ln.tools.gh_json))
    return (
        (1, low)
        if low
        else (queue_machine.SLOTS, f"the count of {queue_machine.SLOTS}")
    )


def _budget_left(ln: Landing) -> int:
    """The seconds the landing's two merge budgets leave, which `LAND_DEADLINE` counts."""
    spent = ln.tools.clock() - ln.ledger.t_start
    return max(0, int(2 * ln.opts.merge_timeout - spent))


def _wait(ln: Landing) -> Release | None:
    """Poll for a slot while the merge budgets last; the call that frees it, or None."""
    o = ln.opts
    budget = _budget_left(ln)
    lock = lock_of(ln)
    waiting = OnChange(say)
    waited = 0
    while True:
        cap, why = _cap(ln)
        try:
            release = lock(SLOT_NAMES, cap)
        except OSError as exc:
            say(
                f"could not open the landing slots' locks ({exc}); going on without one"
            )
            return None
        if release:
            say(f"took a landing slot after {waited}s")
            return release
        if waited + o.merge_poll > budget:
            say(
                f"every landing slot stayed held for {waited}s, and the merge budgets have "
                f"{budget - waited}s left; going on without one"
            )
            return None
        waiting(
            f"waiting for a landing slot: {cap} or more landings are between their merge and "
            f"their verdict, the limit under {why}"
        )
        ln.tools.sleep(o.merge_poll)
        waited += o.merge_poll


@contextlib.contextmanager
def held(ln: Landing) -> Generator[None]:
    """Wait for a landing slot, hold it while the block runs, and free it however it ends.

    Inside the block, `ln.give_up_slot` frees the slot early, and the block's end then frees
    nothing more. An early release that fails is ignored, so the landing goes on.
    """
    release = _wait(ln)
    outside = ln.give_up_slot

    def give_up() -> None:
        nonlocal release
        if release:
            freed, release = release, None
            with contextlib.suppress(OSError):
                freed()
            say("gave up the landing slot: this landing gates no tag")

    ln.give_up_slot = give_up
    try:
        yield
    finally:
        ln.give_up_slot = outside
        if release:
            release()


def _held_by_another(lock: Locker, names: Sequence[str]) -> bool:
    """Whether another landing holds one of `names`; False when the files cannot be locked."""
    try:
        release = lock(names, 1)
    except OSError:
        return False
    if release:
        release()
    return release is None


def _why(rule: Rule, asked: QueueState) -> str:
    """The reason a landing gives for the bar `rule` names, over the state it was read on."""
    match rule:
        case Rule.HOLD:
            return f"{asked.hold}, and this PR changes what Flux applies"
        case Rule.WINDOW:
            return (
                "inside the weekly reboot's no-promotion window, another landing is past "
                "its merge, and this PR changes what Flux applies"
            )
        case Rule.WINDOW_STACKED:
            return "it changes what Flux applies inside the weekly reboot's no-promotion window"


def _read(ln: Landing, lock: Locker, asked: QueueState, fact: Fact) -> QueueState:
    """`asked` with `fact` read. A read that fails reads as the value that bars nothing."""
    match fact:
        case Fact.HOLD if ln.opts.clear_deploy_hold:
            # `hold_clear.refuse` judged the hold just before.
            return replace(asked, hold="")
        case Fact.HOLD:
            hold = live_limit.fail_open(
                lambda: pin_gate.hold_problem(ln.tools.flux.pins.hold())
            )
            if hold:
                transitions.hold_read(ln.tools.logger, ln.opts.pr, ln.tools.now(), hold)
            return replace(asked, hold=hold or "")
        case Fact.WINDOW:
            in_window = live_limit.fail_open(ln.tools.in_reboot_window)
            return replace(asked, in_window=bool(in_window))
        case Fact.PAST_MERGE:
            return replace(asked, past_merge=_held_by_another(lock, SLOT_NAMES))


def _ask(ln: Landing, kind: Kind, stacked: bool = False) -> str:
    """Why `ln`'s PR, of `kind`, may not merge now; "" when nothing bars it.

    Args:
        stacked: Whether a holder would stack the PR, and so merge it before it holds a slot.
    """
    lock = lock_of(ln)
    asked = QueueState(
        Place(ln.opts.pr, kind=kind),
        Asks.MERGE,
        stacked=stacked,
    )
    while True:
        (grant,) = queue_machine.schedule(asked)
        if not isinstance(grant, Read):
            return _why(grant.rule, asked) if isinstance(grant, Barred) else ""
        asked = _read(ln, lock, asked, grant.fact)


def kind_of(ln: Landing, head: str) -> tuple[Kind, str]:
    """What `ln`'s PR changes at `head`, and why it lands alone; "" when it stacks."""
    try:
        kind = live_limit.kind(ln.changed_paths(head))
    except (gh_read.GhReadFailed, ValueError) as exc:
        return Kind.UNREAD, f"its files could not be read ({exc})"
    return kind, PIN_ALONE if kind is Kind.PIN else ""


def _kind(ln: Landing, head: str) -> Kind:
    """The kind of the PR's files at `head`; `Kind.UNREAD` when they cannot be read."""
    paths = live_limit.fail_open(lambda: ln.changed_paths(head))
    return Kind.UNREAD if paths is None else live_limit.kind(paths)


def bar_member(member: Landing, head: str) -> str:
    """Why the PR `member` lands may not join a batch now; "" when nothing bars it.

    The holder merges its members before any of them holds a slot, so inside the weekly
    reboot's no-promotion window a k8s PR joins no batch: it waits out the window alone.
    """
    return _ask(member, _kind(member, head), stacked=True)


def refuse_before_merge(ln: Landing, head: str) -> None:
    """End the landing with exit 75, merging nothing, while a rule bars its PR from merging.

    It runs when a draft takes the turn, so a barred draft spends no CI run, and again just
    before the merge. `queue_machine.schedule` owns the rules:

    - a k8s PR waits while `DEPLOY_HOLD` holds;
    - a k8s PR waits inside the weekly reboot's no-promotion window while another landing
      holds a slot, so one at a time waits out the window.

    Every read fails open: a rule whose read fails bars nothing.
    """
    why = _ask(ln, _kind(ln, head))
    if why:
        ln.die(
            f"{why}; nothing is merged. Re-run the same command once that clears",
            75,
            Verdict.REFUSED,
        )
