"""The landing slots: how many landings may poll GitHub between their merge and their verdict.

Every landing polls GitHub on one shared token from its merge to its verdict: master CI, the
promotion, the hosts and the health gate. The slots bound how many do that at once, across
both hosts. Before the merge the landing turn (`turn.py`) is the bound: only the landing that
holds it polls its PR's CI. So a landing takes a slot after its merge and its step 1, and holds
it to its verdict. A landing whose step 1 ends it, such as a docs-only PR or one whose grading
moves to a fresh checkout, takes none. A landing whose promotion gates no tag gives its slot up
before its verdict (`Landing.give_up_slot`, `promotion.wait_on_promotion`) and polls on
without one, so a serial PR's drain, which reads the slots (`_read`), does not wait for it.

A slot is one of `queue_machine.SLOTS` lock files on `turn.TURN_HOST`, locked the way the turn
is: a landing there locks a file itself, and a landing on another host locks one through an
ssh session that lasts as long as it holds the slot. A landing takes a free file only while
other landings hold fewer than the cap of them (`flock.lock_below`), so a cap below that count
counts every holder. The lock ends with the landing's process, so a landing that dies frees
its slot, and a slot held over ssh ends when its host stops writing the heartbeat
(`turn.HEARTBEAT_S`). Another landing can then take that slot. So before each step past
its merge, a landing reads whether the session that held its slot or the serial lock has
ended, and takes each lock it lost again (`held`). Before its merge, it reads the serial
lock the same way, and asks the rules again when the lock is lost (`drop_lost_serial`).

The count drops to 1 while the core quota runs low (`live_limit.low_quota`). It bounds only the
landings that hold a slot: one that gave its slot up keeps polling outside it. When the turn host
does not answer, a landing takes one of `FALLBACK_COUNT` slots on its own host instead, so each
host is bounded on its own until the turn host answers again.

The slots are not a safety gate. A landing waits for one only as long as its two merge budgets
leave, which is what `LAND_DEADLINE` counts before the master CI wait
(`hosts/tests/repo_crons/test_lander_deadlines_cover_the_soak.py`), then goes on without one. A landing
that cannot open the lock files goes on without one at once.

`turn.TURN_DIR_ENV` moves the slots with the turn into a directory on this host, so a test that
runs a whole landing never takes a real slot.

The rules that bar a merge are `queue_machine.schedule`'s. `_ask` reads what `schedule` asks
for, takes the serial lock when it says to, and `refuse_before_run` and `refuse_before_merge`
wait out or refuse the bar it names.
"""

import contextlib
import os
from collections.abc import Callable, Generator, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import NoReturn


from deploy_tools.land_lib import (
    gh_read,
    line,
    live_limit,
    pin_gate,
    transitions,
    turn,
)
from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_state import (
    Asks,
    Barred,
    Clears,
    Fact,
    Grant,
    OUT_OF_TURN,
    Kind,
    Place,
    QueueState,
    Read,
    Rule,
    SerialLock,
    TakeSerialLock,
)
from deploy_tools.land_lib.landing import BRANCH, Landing
from deploy_tools.land_lib.outcome import Verdict, say
from deploy_tools.land_lib.serial_lock import (
    SERIAL_NAME,
    record_holder,
    serial_landing,
)
from lib import flock
from lib.progress import OnChange

# Per-host limit `live_limit` set before the slots existed.
FALLBACK_COUNT = 3
_LOCK_DIR = turn.LOCK.parent
SLOT_NAMES = tuple(f"homelab-land-slot-{n}.lock" for n in range(queue_machine.SLOTS))
# DECIDED: 300 s, how often a landing waiting for the serial landing reads whether its PR
# conflicts. One REST read each: 15 waiting landings spend 180 core calls an hour, where a read
# every poll would spend 1,800.
CONFLICT_READ_S = 300
_SERIAL_LIVE = f"landing of a PR that changes {live_limit.SERIAL_WHAT} is live"

Release = Callable[[], None]
Locker = Callable[[Sequence[str], int], Release | None]


def _paths(directory: Path, count: int = queue_machine.SLOTS) -> list[Path]:
    return [directory / name for name in SLOT_NAMES[:count]]


def try_take(paths: list[Path], cap: int) -> Release | None:
    """Take a slot among `paths` on this host without waiting, while fewer than `cap` are held.

    Returns:
        The call that frees the slot, or None while other landings hold `cap` of them.

    Raises:
        OSError: A lock file can be neither opened nor created.
    """
    fd = flock.lock_below([str(p) for p in paths], cap)
    return None if fd is None else lambda: os.close(fd)


def _locker(hostname: str, directory: Path = _LOCK_DIR) -> Locker:
    """The call that locks one of the named files in `directory` under a cap, from `hostname`.

    Off the turn host it locks over ssh. When the turn host does not answer, it locks among
    the first `FALLBACK_COUNT` of the names on this host instead.
    """
    moved = os.environ.get(turn.TURN_DIR_ENV)
    if moved or turn.is_turn_host(hostname):
        here = Path(moved) if moved else directory
        return lambda names, cap: try_take([here / n for n in names], cap)
    unreachable = OnChange(say)

    def lock(names: Sequence[str], cap: int) -> Release | None:
        try:
            return turn.try_take_over_ssh([directory / n for n in names], cap)
        except OSError as exc:
            unreachable(
                f"{turn.TURN_HOST} did not answer for the landing slots ({exc}); counting "
                f"{FALLBACK_COUNT} slots on this host"
            )
            return try_take([directory / n for n in names[:FALLBACK_COUNT]], cap)

    return lock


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
    lock = ln.tools.try_slot or _locker(ln.tools.hostname())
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
def held(ln: Landing) -> Generator[Callable[[], None]]:
    """Wait for a landing slot, hold it while the block runs, and free it however it ends.

    Inside the block, `ln.give_up_slot` frees the slot early, and the block's end then frees
    nothing more. An early release that fails is ignored, so the landing goes on.

    Yields:
        The call that takes the slot and the serial lock again once the ssh session that
        held either ended (`turn.lost`). The pipeline makes it before each step, so a lock
        lost during a step is taken again before the next one. It waits for a slot as
        `held` does, and takes the serial lock only while no other landing holds it. A
        serial lock it cannot take again is a warning on the verdict: the PR has merged, so
        the landing goes on to grade it.
    """
    release = _wait(ln)
    outside = ln.give_up_slot

    def keep() -> None:
        nonlocal release
        if turn.lost(release):
            assert release
            release()
            say(
                "the ssh session that held this landing's slot ended; taking a slot again"
            )
            release = _wait(ln)
        if (
            drop_lost_serial(ln)
            and _take_serial(ln, lock_of(ln)) is not SerialLock.MINE
        ):
            ln.warn(
                "this landing lost the serial lock after its merge and could not take it "
                "again, so another serial landing may run beside it to its verdict"
            )

    def give_up() -> None:
        nonlocal release
        if release:
            freed, release = release, None
            with contextlib.suppress(OSError):
                freed()
            say("gave up the landing slot: this landing gates no tag")

    ln.give_up_slot = give_up
    try:
        yield keep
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


def drop_lost_serial(ln: Landing) -> bool:
    """Give up `ln`'s serial lock once the ssh session that held it ended; whether it had.

    The landing then holds no serial lock, so the rules take it again before a merge
    (`_ask`), or wait for the landing that took it in between.
    """
    if not turn.lost(ln.serial_lock):
        return False
    assert ln.serial_lock
    ln.serial_lock()
    ln.serial_lock = None
    say("the ssh session that held the serial lock ended; asking for it again")
    return True


def give_up_serial(ln: Landing) -> None:
    """Give up `ln`'s serial lock, when it holds one, and log when (`Transitions.serial_released`).

    A release that fails is ignored: the lock still ends with the landing's process.
    """
    if ln.serial_lock is None:
        return
    release, ln.serial_lock = ln.serial_lock, None
    with contextlib.suppress(OSError):
        release()
    ln.transitions.serial_released()


def _take_serial(ln: Landing, lock: Locker) -> SerialLock:
    """Take the serial lock for the rest of the landing; who holds it after the try."""
    try:
        ln.serial_lock = lock([SERIAL_NAME], 1)
    except OSError:
        return SerialLock.FREE
    if not ln.serial_lock:
        return SerialLock.ANOTHERS
    # Only `probe.py landing` and `cc-wait landing-clear` read the name.
    with contextlib.suppress(OSError):
        record_holder(ln.tools.hostname(), ln.opts.pr)
    return SerialLock.MINE


@dataclass(frozen=True)
class Bar:
    """A rule that keeps a PR from merging now.

    Attributes:
        why: The reason, as the landing says it.
        clears: What clears it.
        asked: The queue as the landing had read it when `schedule` named the bar.
    """

    why: str
    clears: Clears
    asked: QueueState


_WAITING = {
    Clears.VERDICTS: (
        "waiting in the landing turn for the landings past their merge to reach their "
        "verdicts"
    ),
    Clears.SERIAL_ENDS: "waiting in line for the serial landing to end",
    Clears.LINE_EMPTIES: "yielding the landing turn to the landings in the line",
}
_CLEARED = {
    Clears.VERDICTS: "the landings past their merge reached their verdicts",
    Clears.SERIAL_ENDS: "the serial landing ended",
    Clears.LINE_EMPTIES: "stopped yielding the landing turn",
}
# Each completes "gave the landing turn back".
_REASONS = {
    Clears.SERIAL_ENDS: "to wait in line for the serial landing to end",
    Clears.LINE_EMPTIES: "to the landings in the line before this serial PR",
}


def _step_out_reason(ln: Landing, bar: Bar) -> str:
    """Why `ln` gives the turn back to wait out `bar`, naming the serial landing's PR.

    A read of the serial lock's holder that fails or names no PR leaves the reason unnamed.
    """
    if bar.clears is Clears.SERIAL_ENDS:
        pr = live_limit.fail_open(lambda: serial_landing(ln.tools.hostname()))
        if pr:
            return f"to wait in line for PR #{pr}'s serial landing to end"
    return _REASONS[bar.clears]


def _why(rule: Rule, asked: QueueState) -> str:
    """The reason a landing gives for the bar `rule` names, over the state it was read on."""
    match rule:
        case Rule.HOLD:
            return f"{asked.hold}, and this PR changes a k8s role"
        case Rule.YIELDS:
            prs = [place.pr for place in asked.places or () if place.head]
            return (
                f"this PR changes {live_limit.SERIAL_WHAT}, and other landings stand in "
                f"the line (#{', #'.join(prs)})"
            )
        case Rule.SERIAL_LIVE:
            a = "another" if asked.me.kind is Kind.SERIAL else "a"
            return f"{a} {_SERIAL_LIVE}"
        case Rule.PAST_MERGE:
            return (
                f"this PR changes {live_limit.SERIAL_WHAT}, and another landing is past "
                "its merge"
            )
        case Rule.WINDOW:
            return (
                "inside the weekly reboot's no-promotion window, another landing is past "
                "its merge, and this PR changes a k8s role"
            )
        case Rule.WINDOW_STACKED:
            return (
                "it changes a k8s role inside the weekly reboot's no-promotion window"
            )
        case Rule.NEXT:
            return "this landing holds the next grant, under which a landing merges nothing"


def _read(ln: Landing, lock: Locker, asked: QueueState, fact: Fact) -> QueueState:
    """`asked` with `fact` read. A read that fails reads as the value that bars nothing."""
    match fact:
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
        case Fact.BUDGET:
            first = _budget_left(ln) - ln.opts.merge_timeout
            return replace(asked, first_budget_left=first)
        case Fact.LINE:
            try:
                waiting = line.waiting(turn.line_of(ln), ln.opts.pr)
                return replace(asked, places=tuple(waiting))
            except OSError:
                return replace(asked, places=())
        case Fact.SERIAL_LOCK:
            held = _held_by_another(lock, [SERIAL_NAME])
            return replace(
                asked, serial_lock=SerialLock.ANOTHERS if held else SerialLock.FREE
            )
        case Fact.PAST_MERGE:
            return replace(asked, past_merge=_held_by_another(lock, SLOT_NAMES))
        case Fact.AHEAD | Fact.JOBS | Fact.MASTER:
            raise ValueError(f"no rule for a merge reads {fact}")


def _decided(ln: Landing, lock: Locker, asked: QueueState) -> tuple[QueueState, Grant]:
    """Read each fact `schedule` asks for; the state then, and the grant that is no read."""
    while True:
        (grant,) = queue_machine.schedule(asked)
        if not isinstance(grant, Read):
            return asked, grant
        asked = _read(ln, lock, asked, grant.fact)


def _ask(ln: Landing, kind: Kind, lock: Locker, stacked: bool = False) -> Bar | None:
    """Why `ln`'s PR, of `kind`, may not merge now; None when nothing bars it.

    It takes the serial lock when `schedule` says to, and keeps it past the verdict
    (`give_up_serial`).

    Args:
        stacked: Whether a holder would stack the PR, and so merge it before it holds a slot.
    """
    asked = QueueState(
        Place(ln.opts.pr, kind=kind),
        Asks.MERGE,
        stacked=stacked,
        serial_lock=SerialLock.MINE if ln.serial_lock else None,
        holds_next=ln.give_up_next is not None,
    )
    while True:
        asked, grant = _decided(ln, lock, asked)
        if isinstance(grant, TakeSerialLock):
            asked = replace(asked, serial_lock=_take_serial(ln, lock))
        elif isinstance(grant, Barred):
            return Bar(_why(grant.rule, asked), grant.clears, asked)
        else:
            return None


def _still_yields(ln: Landing, lock: Locker, bar: Bar) -> Bar | None:
    """The bar of a serial PR's yield to the line, read again; None once it yields no more.

    It reads the merge budget and the line again and keeps every other fact the yield
    began on. It takes no lock: the line empties when the next landing takes the turn, and
    a serial lock taken then would bar that landing's merge.
    """
    asked, grant = _decided(
        ln, lock, replace(bar.asked, places=None, first_budget_left=None)
    )
    if grant == Barred(Rule.YIELDS, Clears.LINE_EMPTIES):
        return Bar(_why(Rule.YIELDS, asked), Clears.LINE_EMPTIES, asked)
    return None


def _conflict_reads(ln: Landing) -> Callable[[int], None]:
    """The call a wait for the serial landing makes each poll, with the seconds it has waited.

    It reads GitHub's `mergeable` for `ln`'s PR at once and every `CONFLICT_READ_S` after,
    and again on the next poll after a CONFLICTING read, because master moving flips the field
    for one read. Two CONFLICTING reads in a row end the landing `merge-conflict`. A read that
    fails reads as no conflict.
    """
    due, conflicting = 0, False

    def read(waited: int) -> None:
        nonlocal due, conflicting
        if waited < due and not conflicting:
            return
        view = live_limit.fail_open(lambda: ln.view("mergeable"))
        now = bool(view) and view.get("mergeable") == "CONFLICTING"
        if now and conflicting:
            ln.die(
                f"PR #{ln.opts.pr} conflicts with {BRANCH}, read while it waited in line for "
                "the serial landing to end — rebase it, push, then re-run this",
                1,
                Verdict.MERGE_CONFLICT,
            )
        conflicting, due = now, waited + CONFLICT_READ_S

    return read


def _wait_out(ln: Landing, kind: Kind, lock: Locker, bar: Bar) -> Bar | None:
    """Wait while the bar on `ln`'s PR stays one that `bar.clears` clears.

    The wait ends when the merge budgets run out. A wait in the turn ends after
    `queue_machine.DRAIN_S` at the latest, because no other landing merges while it lasts. A
    wait for the serial landing gives the turn back, so it holds nothing another landing
    needs, and only the budgets bound it: the serial lock is held from the serial draft's
    turn, through its CI run, its merge and its deploy, which is longer than `DRAIN_S`
    measures. A serial PR's yield to the line gives the turn back too, and ends once it
    yields no more (`_still_yields`). The rules run again once the turn is taken back. No
    holder of the turn reads the head of a landing in either wait, so both read its own PR's
    mergeability
    (`_conflict_reads`). Each poll of a wait for the serial landing adds its seconds to
    `ln.ledger.serial_wait` as it passes, each poll of a yield adds them to
    `ln.ledger.yield_wait`, and each poll of a wait for the verdicts adds them to
    `ln.ledger.drain_wait`, so a landing that ends during any of them records it.

    Returns:
        The bar the wait ended on: None once nothing bars the PR, a bar of another kind as
        soon as one applies, and `Clears.NEVER` with the reason when time ran out.

    Raises:
        Outcome: `merge-conflict`, when the PR conflicts with master during a wait with the
            turn given back.
    """
    o = ln.opts
    budget = _budget_left(ln)
    if bar.clears is Clears.VERDICTS:
        budget = min(queue_machine.DRAIN_S, budget)
    serial = bar.clears is Clears.SERIAL_ENDS
    draining = bar.clears is Clears.VERDICTS
    yielding = bar.clears is Clears.LINE_EMPTIES
    conflicts = _conflict_reads(ln) if bar.clears in OUT_OF_TURN else None
    waiting = OnChange(say)
    waited = 0
    while waited + o.merge_poll <= budget:
        if conflicts:
            conflicts(waited)
        waiting(f"{_WAITING[bar.clears]}: {bar.why}")
        ln.tools.sleep(o.merge_poll)
        waited += o.merge_poll
        if serial:
            ln.ledger.serial_wait += o.merge_poll
        if draining:
            ln.ledger.drain_wait += o.merge_poll
        if yielding:
            ln.ledger.yield_wait += o.merge_poll
            now = _still_yields(ln, lock, bar)
        else:
            now = _ask(ln, kind, lock)
        if now is None:
            say(f"{_CLEARED[bar.clears]} after {waited}s")
            return None
        if now.clears is not bar.clears:
            return now
        bar = now
    return Bar(
        f"{bar.why}, after {waited}s of {_WAITING[bar.clears]}", Clears.NEVER, bar.asked
    )


def _bar_after_waits(ln: Landing, head: str, in_turn_waits: bool) -> Bar | None:
    """The bar on `ln`'s PR at `head` once every wait that can clear it has run.

    A live serial landing, and a serial PR's yield to the line, are waited out with the turn
    given back, which is asked for again before `schedule` is asked once more
    (`Landing.without_turn`). With `in_turn_waits`, a landing that
    holds the turn waits there for the landings past their merge to reach their verdicts.

    Returns:
        The bar the PR still has, or None when nothing bars it.
    """
    kind, lock = _kind(ln, head), lock_of(ln)
    bar = _ask(ln, kind, lock)
    while bar is not None:
        if bar.clears in OUT_OF_TURN:
            bar = ln.without_turn(
                partial(_wait_out, ln, kind, lock, bar), _step_out_reason(ln, bar)
            ) or _ask(ln, kind, lock)
        elif bar.clears is Clears.VERDICTS and in_turn_waits and ln.give_back_turn:
            bar = _wait_out(ln, kind, lock, bar)
        else:
            break
    return bar


def kind_of(ln: Landing, head: str) -> tuple[Kind, str]:
    """What `ln`'s PR changes at `head`, and why that kind lands alone; "" when it stacks."""
    try:
        kind = live_limit.kind(ln.changed_paths(head))
    except (gh_read.GhReadFailed, ValueError) as exc:
        return Kind.UNREAD, f"its files could not be read ({exc})"
    serial = kind is Kind.SERIAL
    return kind, f"it changes {live_limit.SERIAL_WHAT}" if serial else ""


def _kind(ln: Landing, head: str) -> Kind:
    """The kind of the PR's files at `head`; `Kind.UNREAD` when they cannot be read."""
    paths = live_limit.fail_open(lambda: ln.changed_paths(head))
    return Kind.UNREAD if paths is None else live_limit.kind(paths)


def lock_of(ln: Landing) -> Locker:
    """The call that locks one of the named files beside the turn's lock, as `ln` reaches them."""
    return ln.tools.try_slot or _locker(ln.tools.hostname())


def bar_member(member: Landing, head: str) -> str:
    """Why the PR `member` lands may not join a batch now; "" when nothing bars it.

    The holder merges its members before any of them holds a slot, so inside the weekly
    reboot's no-promotion window a k8s PR joins no batch: it waits out the window alone.
    """
    bar = _ask(member, _kind(member, head), lock_of(member), stacked=True)
    return bar.why if bar else ""


def _refuse(ln: Landing, why: str) -> NoReturn:
    ln.die(
        f"{why}; nothing is merged. Re-run the same command once that clears",
        75,
        Verdict.REFUSED,
    )


def refuse_before_run(ln: Landing, head: str) -> None:
    """End the landing of a draft that takes the turn while a rule bars it, before its run.

    A live serial landing is waited out first, so the draft spends no run beside it, and so
    is a serial draft's yield to the line, so the drafts in the line run before it. A bar
    that the landings past their merge clear (`Clears.VERDICTS`) lets the run start: the turn keeps
    other merges out during the run, and `refuse_before_merge` waits out the rest.
    """
    bar = _bar_after_waits(ln, head, in_turn_waits=False)
    if bar and bar.clears is not Clears.VERDICTS:
        _refuse(ln, bar.why)
    if bar:
        say(f"{bar.why}; starting its run, and it waits in the turn for that to clear")


def refuse_before_merge(ln: Landing, head: str) -> None:
    """End the landing with exit 75, merging nothing, while a rule bars its PR from merging.

    It runs just before the merge, and `refuse_before_run` runs the same rules when a draft
    takes the turn. `queue_machine.schedule` owns the rules, and this is how a landing waits on
    each, for a PR of `live_limit.kind`:

    - a k8s or serial PR waits while `DEPLOY_HOLD` holds;
    - every PR but a `Kind.QUIET` one waits while another landing holds the serial
      lock. Outside the no-promotion window it waits in line, with the landing turn given
      back, for that landing to end, and refuses only once its merge budgets run out. A PR
      that conflicts with master during that wait ends `merge-conflict` there. A
      quiet PR waits on no promotion, so the serial landing's cannot fail it;
    - outside the no-promotion window, a serial PR yields the landing turn while other
      landings stand in the line, before it takes the serial lock. It waits with the turn
      given back until the line empties or its merge budgets leave one `merge_timeout`,
      then takes the turn whoever stands there;
    - a serial PR waits while another landing holds a slot, and keeps the serial lock past
      its verdict, a fresh grading's included, so every other PR waits for it. While it
      holds the landing turn (`ln.give_back_turn`), it waits up to `queue_machine.DRAIN_S`
      for those landings to reach their verdicts before it refuses, because no other landing
      merges meanwhile;
    - a k8s or serial PR waits inside the weekly reboot's no-promotion window while another
      landing holds a slot, so one at a time waits out the window.

    Every read fails open: a rule whose read fails bars nothing.
    """
    bar = _bar_after_waits(ln, head, in_turn_waits=True)
    if bar:
        _refuse(ln, bar.why)
