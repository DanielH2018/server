"""The `fanout-headroom` source for cc-wait: whether `fanout.py place launch` would place a batch.

`cc-wait fanout-headroom [--batches N] [--host HOST]` runs this through
`.claude/wait-sources/fanout-headroom`. It answers the question an orchestrator refilling a
fan-out asks between launches, "would a launch place now?", which `cc-wait fanout <run-id>`
answers only for the runs it names.

    fanout.py headroom --describe                 # terminal states, as JSON
    fanout.py headroom [--batches N] [--host H]   # the state now, one JSON line

ONE DEFINITION OF A PLACEMENT. This reads the hosts with `place.candidate_readings` and
decides with `place.placement`, the two calls `launch` makes, over `--batches` placeholder
names. So `room` here and `launch`'s exit 3 cannot disagree on memory headroom, the live-batch
cap, the ssh budget or the signing gate. It reads `launch_gates.over_landing_queue` first, the
one gate a drained landing queue clears, and a deep queue reads `full` before any ssh or
`gh api` call. A landing count that cannot be read also reads `full`, with the read error as
the detail: launch goes ahead without the gate then, but an unreadable count is no proof
that the queue drained, and a wait that ended `room` on it sent launches to a refusal.
The gates that read issue bodies (labels, solo-only, shared files, a live claim) are not
read: no wait clears them.

A launch holds `fanout_lib.launch_lock` while it places. A read taken then would count the
manifests before that launch saved its batches, so the probe reads nothing and reports `full`
naming the holder. Every waiter that wakes on one freed slot would otherwise read `room`.

THE STATE.

    full             (open)  launch would place nothing, or the probe cannot tell; the
                             detail is launch's own reason or the read that failed
    room             0       launch would place every one of the N batches
    no-signing-host  6       no readable host signs commits GitHub verifies

`full` is launch's own refusal, with one exception: when the landing count cannot be read,
`launch` fails open and would place, but the probe holds and names the failed read.
`place.placement` skips a host at its live-batch cap and places on the next host with
memory headroom, so `room` means some host has both. With every host out of one or the
other, `full` carries the refusal launch prints.

A host that cannot be read drops out, as in launch, and is named in the detail. No readable
host, or an unreadable GitHub signing-key list, is a failed read: the probe exits 1 and
cc-wait retries it.

A FRESH READ EVERY TIME. Each read spends one HTTP GET to deploy-ui, one ssh connection to
daniel-server and one `gh api` call, at a 120s interval. The source does not declare `remote`, so cc-wait never answers a
wait from another wait's reading. The ssh connection goes through the transport's
control socket (`lib.ssh.control_dir`), which a `launch` started within `MUX_PERSIST_S` reuses
rather than opening another against `ufw limit ssh`.
"""

import contextlib
import io
import json
import sys
from enum import StrEnum
from pathlib import Path

from dev.fanout_lib import launch_lock
from dev.fanout_lib import manifest as manifest_mod
from dev.fanout_lib import place
from dev.fanout_lib.launch_gates import over_landing_queue
from dev.fanout_lib.placement import HostReading
from dev.fanout_lib.transport import HOSTS, Tools, registered_keys
from lib.cli_help import ArgumentParser, refuse_help_under_describe
from lib.exit_codes import FANOUT_PLACE_NO_SIGNING_HOST
from lib.wait_reading import Reading


class State(StrEnum):
    FULL = "full"
    ROOM = "room"
    NO_SIGNING_HOST = "no-signing-host"


TERMINAL: dict[State, int] = {
    State.ROOM: 0,
    State.NO_SIGNING_HOST: FANOUT_PLACE_NO_SIGNING_HOST,
}


class Unreadable(Exception):
    """No host, or the account's signing keys, could be read, so there is no verdict."""


def _messages(stderr: str, kind: str) -> list[str]:
    """The text after `: <kind>: ` on each line `lib.cli_help.error` or `warn` printed."""
    marker = f": {kind}: "
    return [ln.split(marker, 1)[1] for ln in stderr.splitlines() if marker in ln]


def _decide(
    names: list[str],
    good: list[HostReading],
    pin: str | None,
    root: Path,
    multiplexed: bool,
) -> tuple[list[tuple[str, str]] | None, list[str]]:
    """`place.placement`'s answer, with the errors it printed instead of printing them."""
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        placed = place.placement(names, good, pin, root, multiplexed)
    return placed, _messages(err.getvalue(), "error")


def read(
    tools: Tools, batches: int, pin: str | None, root: Path = manifest_mod.MANIFEST_DIR
) -> Reading[State]:
    """Whether a launch of `batches` batches would place, as cc-wait's state and detail.

    Args:
        tools: the process boundary.
        batches: how many batches the launch would carry.
        pin: the host `--host` would pin the launch to, or None to let placement choose.
        root: the manifest directory the live-batch cap counts, which also holds the
            launch lock.

    Raises:
        Unreadable: no host could be read, or the registered signing keys could not.
    """
    launching = launch_lock.holder(root)
    if launching is not None:
        return Reading(State.FULL, f"launch lock held by {launching}")
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        deep = over_landing_queue(tools, hold_unreadable=True)
    if deep:
        return Reading(State.FULL, " | ".join(_messages(err.getvalue(), "error"))[:600])
    queue_warnings = _messages(err.getvalue(), "warning")
    registered = registered_keys(tools)
    if isinstance(registered, str):
        raise Unreadable(registered)
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        good = place.candidate_readings(
            tools, registered, [pin] if pin else list(HOSTS), root
        )
    warnings = queue_warnings + _messages(err.getvalue(), "warning")
    if good == FANOUT_PLACE_NO_SIGNING_HOST:
        detail = " | ".join(_messages(err.getvalue(), "error") + warnings)
        return Reading(State.NO_SIGNING_HOST, detail[:600])
    if isinstance(good, int):
        raise Unreadable(" | ".join(warnings) or "no host could be read")
    names = [str(n) for n in range(1, batches + 1)]
    placed, errors = _decide(names, good, pin, root, tools.multiplexed())
    if placed is not None:
        where = ", ".join(sorted({host for _, host in placed}))
        detail = f"{batches} batch(es) would place on {where}"
        return Reading(State.ROOM, "; ".join([detail, *warnings])[:600])
    return Reading(State.FULL, " | ".join(errors + warnings)[:600])


def describe() -> dict:
    # DECIDED: not `remote`, although a read spends ssh and a `gh api` call (#6758). cc-wait
    # serves a remote source's reading to any wait with the same arguments and cwd for 0.9 of
    # the interval. In practice that wait is the same orchestrator's next one, started just
    # after it launched into the `room` the previous wait ended on. `room` is the one state a
    # launch undoes, so the replay ended the next wait `room` on a host that launch had filled,
    # and the launch after it was refused (2026-10-31, 2026-11-01). Sharing saves nothing across
    # sessions, because the cache key carries the cwd.
    return {"terminal": TERMINAL, "interval_s": 120}


def main(argv: list[str] | None = None, tools: Tools | None = None) -> int:
    parser = ArgumentParser(
        prog="fanout.py headroom", description=(__doc__ or "").partition("\n")[0]
    )
    parser.add_argument("--describe", action="store_true")
    parser.add_argument(
        "--batches",
        type=int,
        default=1,
        help="how many batches the launch would carry (default 1)",
    )
    parser.add_argument(
        "--host", choices=HOSTS, help="the host a `--host` launch would pin to"
    )
    refuse_help_under_describe(parser, argv)
    ns = parser.parse_args(argv)
    if ns.batches < 1:
        parser.error("--batches must be at least 1")
    if ns.describe:
        print(json.dumps(describe()))
        return 0
    try:
        print(read(tools or Tools(), ns.batches, ns.host).to_json())
    except Unreadable as exc:
        print(f"fanout_headroom: {exc}", file=sys.stderr)
        return 1
    return 0
