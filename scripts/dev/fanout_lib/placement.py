"""Pure placement over (host, cap, held, live_agents).

Decides; does not fetch. The one read it needs is transport.host_read_command — READ_COMMAND's
memory lines plus the signing-key line transport appends — run by transport.read_host.
On the control-plane host, placement also holds a floor under the host's MemAvailable.

A slice's file cache counts as room, because the kernel drops it before `memory.high` throttles
anyone. On daniel-box the cache is most of what the slice holds.

A host has one reading per account a batch can run as there. Its reservations and its live-batch
cap are counted once for the host, because both accounts' batches use the same memory.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from dev.fanout_lib.account import account_of

# DECIDED: 2.0 GiB per agent, just over the anon memory of the largest batch measured. The query is
# `claude_fanout_batch_memory_bytes{kind="anon"}`; raise this if a week of it passes 2 GiB.
RESERVATION_BYTES = 2_147_483_648

# DECIDED: daniel-box admits a batch only while 8 GiB of MemAvailable remains after it, because the
# fleet's cgroup caps cannot see the memory k3s needs. daniel-server runs no control plane, so the
# cgroup rule is enough there.
CONTROL_PLANE_HOST = "daniel-box"
MEMAVAILABLE_FLOOR_BYTES = 8 * 1024**3


def slice_read(cgroup: str) -> str:
    """The shell that prints two lines for the slice at `cgroup`: the bytes it holds, its memory.high.

    The bytes held are memory.current less the file cache. A file on a tmpfs stays in them, because
    the kernel keeps its pages on the anon lists and cannot drop them.
    """
    held = 'NR==1{v=$1} /^(in)?active_file /{v-=$2} END{printf "%.0f\\n", v}'
    return (
        f"awk '{held}' {cgroup}/memory.current {cgroup}/memory.stat; "
        f"cat {cgroup}/memory.high; "
    )


# Seven lines in fixed order: `slice_read` of user.slice and of the reading user's
# user-<uid>.slice, the count of live `claude` processes, the host's MemAvailable in kB, then the
# host's commit-signing key. memory.high is an integer or `max`, and
# MemAvailable is `none` when /proc/meminfo has no such line. The key goes last because it can span
# many lines, and it rides this read to save an ssh connection.
# Both slices are read because either cap can throttle an agent.
# `pgrep -c` exits 1 on zero, so the count is read from stdout. awk prints kB because mawk writes a
# large product in scientific notation.
READ_COMMAND = (
    "u=$(id -u); "
    + slice_read("/sys/fs/cgroup/user.slice")
    + slice_read("/sys/fs/cgroup/user.slice/user-$u.slice")
    + "pgrep -c -x claude -u $u; "
    'awk \'/^MemAvailable:/{v=$2} END{print (v=="" ? "none" : v)}\' /proc/meminfo'
)


@dataclass(frozen=True)
class HostReading:
    """One host's memory-cgroup reading: both caps, what both slices hold, live agent count.

    Attributes:
        host: the host the reading came from.
        cap_bytes: the fleet cap — user.slice memory.high, or None when no drop-in caps it.
        held_bytes: user.slice's memory less its file cache.
        plane_cap_bytes: the login-plane cap — the reading user's user-<uid>.slice
            memory.high, or None when no drop-in caps it. An agent runs as a transient user
            service inside that slice, so this bounds it as surely as the fleet cap above does.
        plane_held_bytes: user-<uid>.slice's memory less its file cache.
        live_agents: how many `claude` processes the reading user is running. Read and reported —
            `read` prints it and NoHeadroom names it — but never scored: placement decides
            on headroom alone (spec §2), because a host's agents are already priced into
            the memory the reading measures.
        signing_key: what the host's signing-key read printed, carried for the launch gate
            in fanout_lib.place (fanout_lib.signing) and, like live_agents, never scored here.
        mem_available_bytes: the host's MemAvailable, or None when the read had none. Scored
            only on CONTROL_PLANE_HOST, where None refuses the host.
        user: the `fanout_lib.account` user that took the reading, "" for the launcher's own.
    """

    host: str
    cap_bytes: int | None
    held_bytes: int
    plane_cap_bytes: int | None
    plane_held_bytes: int
    live_agents: int
    # Defaults empty, which `signing.unverified_reason` refuses, so a reading built without a key
    # fails the gate closed.
    signing_key: str = ""
    # Raw unit blocks, as `unit_state.MARKER` delimits them; parsing is `status.parse_status`'s job.
    # Never scored here.
    unit_states: str = ""
    # Defaults to None, which refuses CONTROL_PLANE_HOST, so a reading built without it fails closed
    # there.
    mem_available_bytes: int | None = None
    user: str = ""

    @property
    def login(self) -> str:
        """Where the reading was taken: `host`, or `<user>@<host>` for another user."""
        return account_of(self.user).login(self.host)


class NoHeadroom(Exception):
    """Neither host can take the batch; str() carries every host's numbers."""


def parse_reading(host: str, stdout: str) -> HostReading:
    """Parse transport.host_read_command's seven-line output into a HostReading.

    The line order is READ_COMMAND's, with the signing key last: fleet held, fleet high,
    plane held, plane high, live-agent count, MemAvailable in kB (or `none`), signing key.

    A host answering an older shape, without the plane read or the MemAvailable line, is a
    parse error naming the host, not a reading with the missing part guessed at. The read and this parser ship together, and a fabricated plane cap is the bad
    placement the plane read exists to prevent, while a fabricated key is a gate that passes
    everything.

    Args:
        host: the host the reading came from.
        stdout: the command's stdout, one value per line in that order. Either high can read
            `max`.

    Returns:
        The parsed reading.

    Raises:
        ValueError: the output is not exactly seven non-blank lines, or a numeric field does
            not parse as an integer. The message names the line count and never the output:
            `user.signingkey` can point at a private key file, and a read on a host
            configured that way would put its contents in this message.
    """
    lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]
    if len(lines) != 7:
        raise ValueError(
            "%s: expected 7 lines from the host read, got %d" % (host, len(lines))
        )
    held, high, plane_held, plane_high, agents, available_kb, signing_key = lines
    cap = None if high == "max" else int(high)
    plane_cap = None if plane_high == "max" else int(plane_high)
    available = None if available_kb == "none" else int(available_kb) * 1024
    return HostReading(
        host,
        cap,
        int(held),
        plane_cap,
        int(plane_held),
        int(agents),
        signing_key,
        mem_available_bytes=available,
    )


def _headrooms(reading: HostReading, reservation: int) -> dict[str, int]:
    """Bytes free after one reservation, per bounding side, keyed by that side's name.

    A cgroup side whose cap read `max` does not bound the host and is left out, so an entirely
    uncapped host maps to nothing at all. On CONTROL_PLANE_HOST a capped host also gets the
    MemAvailable side: what stays above MEMAVAILABLE_FLOOR_BYTES after the reservation. An
    unreadable MemAvailable there prices that side at minus one reservation, which no batch fits.
    """
    sides = (
        ("fleet", reading.cap_bytes, reading.held_bytes),
        ("login-plane", reading.plane_cap_bytes, reading.plane_held_bytes),
    )
    rooms = {
        name: cap - held - reservation for name, cap, held in sides if cap is not None
    }
    if rooms and reading.host == CONTROL_PLANE_HOST:
        available = reading.mem_available_bytes
        rooms["MemAvailable floor"] = (
            -reservation
            if available is None
            else available - MEMAVAILABLE_FLOOR_BYTES - reservation
        )
    return rooms


def headroom(reading: HostReading, reservation: int = RESERVATION_BYTES) -> int | None:
    """Bytes free under the TIGHTEST bound after one reservation, or None.

    An agent is throttled by whichever of the fleet cap (user.slice) and the login-plane cap
    (user-<uid>.slice) it reaches first, so the smaller headroom is the host's real headroom.
    On CONTROL_PLANE_HOST the MemAvailable floor is a third bound: k3s's memory sits outside
    both cgroups, so only the host-wide number sees it.
    One reservation, not two: the agent's memory counts against both cgroups at once, since
    one is the other's parent. A cap read as `max` does not bound that side and drops out of
    the comparison; when neither side is capped the host is uncapped and returns None, which
    `place` reads as "not a candidate" — nothing bounds an agent there.
    """
    rooms = _headrooms(reading, reservation)
    return min(rooms.values()) if rooms else None


def _describe(
    readings: Sequence[HostReading], used: dict[str, int], reservation: int
) -> str:
    # Names the side the number came from: it is a min() over two caps, and this string is all an
    # exit 3 tells the operator.
    parts = []
    for r in readings:
        rooms = _headrooms(r, reservation)
        if rooms:
            side = min(rooms, key=lambda name: rooms[name])
            if side == "MemAvailable floor" and r.mem_available_bytes is None:
                shown = "MemAvailable unreadable, refused"
            else:
                shown = "%.1f GiB free under its %s%s" % (
                    (rooms[side] - used[r.host]) / 1024**3,
                    side,
                    "" if side == "MemAvailable floor" else " cap",
                )
        else:
            shown = "uncapped"
        parts.append("%s: %s (%d live agents)" % (r.login, shown, r.live_agents))
    return "; ".join(parts)


def place(
    batches: Sequence[str],
    readings: Sequence[HostReading],
    pins: Mapping[str, str] | None = None,
    reservation: int = RESERVATION_BYTES,
    slots: Mapping[str, int] | None = None,
    user_of: Callable[[str, str], str] = lambda _batch, _host: "",
) -> list[tuple[str, str]]:
    """Assign each batch a host, most headroom first, spending one reservation per placement.

    Pinned batches are placed before the rest, so a free batch listed first cannot spend the
    reservation or slot the pinned host had left for a batch that may run nowhere else.

    Args:
        batches: the batch names to place, in order.
        readings: the current headroom reading for every candidate host.
        pins: the host each pinned batch must run on, keyed by batch. A pinned batch is
            refused rather than sent elsewhere when its host runs out of headroom. A batch
            absent from the mapping goes to whichever host has the most room.
        reservation: bytes reserved per placed batch (default RESERVATION_BYTES).
        slots: how many more batches each host may take before its live-batch cap, keyed by
            host. A host at zero is skipped, so a batch falls back to the host with the next
            most headroom instead of being refused for the cap of the one it preferred. A
            host absent from the mapping is not capped here; None caps none.
        user_of: which account's reading a batch is scored on, from the batch and the host. A
            host with no reading by that account is no candidate for the batch.

    Returns:
        One (batch, host) pair per batch, in input order.

    Raises:
        NoHeadroom: no candidate host (the pinned one, or any host, per `pin`) has room
            left for a batch.
    """
    pins = pins or {}
    used = {r.host: 0 for r in readings}
    placed_on = {r.host: 0 for r in readings}
    placed = {}
    for batch in sorted(batches, key=lambda b: b not in pins):
        pin = pins.get(batch)
        candidates = []
        for r in readings:
            if (pin and r.host != pin) or r.user != user_of(batch, r.host):
                continue
            if slots is not None and slots.get(r.host, 1) - placed_on[r.host] <= 0:
                continue
            room = headroom(r, reservation)
            if room is None:
                continue
            room -= used[r.host]
            if room >= 0:
                candidates.append((room, r.host))
        if not candidates:
            raise NoHeadroom(
                "no headroom for batch %s%s — %s"
                % (
                    batch,
                    f" on {pin}, the host it is pinned to" if pin else "",
                    _describe(readings, used, reservation),
                )
            )
        _, host = max(candidates)
        used[host] += reservation
        placed_on[host] += 1
        placed[batch] = host
    return [(batch, placed[batch]) for batch in batches]
