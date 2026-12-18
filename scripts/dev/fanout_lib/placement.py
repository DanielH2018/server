"""Pure placement over (host, cap, current, live_agents).

Decides; does not fetch. The one read it needs is transport.HOST_READ_COMMAND — READ_COMMAND's
memory lines plus the signing-key line transport appends — run by transport.read_host.
On the control-plane host, placement also holds a floor under the host's MemAvailable.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

# DECIDED: 2.0 GiB per agent (#5667, 2026-10-29). Over the 7 days to 2026-10-29, 177 batches
# on the per-batch series (`claude_fanout_batch_memory_bytes{kind="anon"}`, 30s samples)
# peaked at 1781 MiB of anon on daniel-server and 1544 MiB on daniel-box. Whole-suite runs peak
# at 2473 MiB and are refused inside a batch. 2.0 GiB sits 267 MiB above the largest batch, and
# the margin is there because 30s sampling understates a short pytest spike. Raise it if a week
# of that query passes 2 GiB. The `peak` kind counts page cache and is not what this reserves.
# The reservation rarely binds: headroom subtracts the whole cgroup's memory.current, page
# cache included, so the cache binds first, and daniel-server's live cap binds before either.
# On daniel-box the MemAvailable floor below often binds before any of them.
RESERVATION_BYTES = 2_147_483_648

# DECIDED: daniel-box admits a batch only while 8 GiB of MemAvailable remains after it (#11411,
# operator ruling 2026-12-04). On 2026-12-03 the fleet stayed under its 20 GiB cap while host
# MemAvailable fell to 1.4 GiB, and k3s exited five times: the cgroup caps cannot see k3s's
# share of the host. 8 GiB is the floor `hosts/components/claude-code/defaults/main.yml` derives
# its fleet cap from, and #11267 names it. Each batch is priced at RESERVATION_BYTES, the
# figure #11411 uses. daniel-server keeps the cgroup rule alone: it runs no control plane, and on
# 2026-11-20 its MemAvailable stayed at or above 20.7 GiB while its fleet peaked.
CONTROL_PLANE_HOST = "daniel-box"
MEMAVAILABLE_FLOOR_BYTES = 8 * 1024**3

# Seven lines in fixed order: user.slice memory.current and memory.high, the reading user's
# user-<uid>.slice memory.current and memory.high, the count of live `claude` processes, the host's
# MemAvailable in kB, then the host's commit-signing key. memory.high is an integer or `max`.
# `pgrep -c` exits 1 on zero, so the count is read from stdout. MemAvailable prints `none` when
# /proc/meminfo has no such line, so only the control-plane host refuses on it; awk prints kB
# because mawk writes a large product in scientific notation.
# The signing key rides this read because the ssh budget has no room for another connection; it goes
# last because it carries spaces and can span many lines.
# Both slices are read because an agent is throttled by both: the login-plane cap can be full while
# the fleet cap has room. The uid is the reading user's own, never a constant: the `claude` agent
# user launches into its own slice.
READ_COMMAND = (
    "u=$(id -u); "
    "cat /sys/fs/cgroup/user.slice/memory.current /sys/fs/cgroup/user.slice/memory.high "
    "/sys/fs/cgroup/user.slice/user-$u.slice/memory.current "
    "/sys/fs/cgroup/user.slice/user-$u.slice/memory.high; "
    "pgrep -c -x claude -u $u; "
    'awk \'/^MemAvailable:/{v=$2} END{print (v=="" ? "none" : v)}\' /proc/meminfo'
)


@dataclass(frozen=True)
class HostReading:
    """One host's memory-cgroup reading: both caps, both current usages, live agent count.

    Attributes:
        host: the host the reading came from.
        cap_bytes: the fleet cap — user.slice memory.high, or None when no drop-in caps it.
        current_bytes: user.slice memory.current.
        plane_cap_bytes: the login-plane cap — the reading user's user-<uid>.slice
            memory.high, or None when no drop-in caps it. An agent runs as a transient user
            service inside that slice, so this bounds it as surely as the fleet cap above does.
        plane_current_bytes: user-<uid>.slice memory.current.
        live_agents: how many `claude` processes the reading user is running. Read and reported —
            `read` prints it and NoHeadroom names it — but never scored: placement decides
            on headroom alone (spec §2), because a host's agents are already priced into
            the memory the reading measures.
        signing_key: what the host's signing-key read printed, carried for the launch gate
            in fanout_lib.place (fanout_lib.signing) and, like live_agents, never scored here.
        mem_available_bytes: the host's MemAvailable, or None when the read had none. Scored
            only on CONTROL_PLANE_HOST, where None refuses the host.
    """

    host: str
    cap_bytes: int | None
    current_bytes: int
    plane_cap_bytes: int | None
    plane_current_bytes: int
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


class NoHeadroom(Exception):
    """Neither host can take the batch; str() carries every host's numbers."""


def parse_reading(host: str, stdout: str) -> HostReading:
    """Parse transport.HOST_READ_COMMAND's seven-line output into a HostReading.

    The line order is READ_COMMAND's, with the signing key last: fleet current, fleet high,
    plane current, plane high, live-agent count, MemAvailable in kB (or `none`), signing key.

    A host answering an older shape, without the plane read or the MemAvailable line, is a
    parse error naming the host, not a reading with the missing part guessed at. The read and this parser ship together, and a fabricated plane cap is the bad
    placement the plane read exists to prevent, while a fabricated key is a gate that passes
    everything.

    Args:
        host: the host the reading came from.
        stdout: the command's stdout — user.slice's memory.current and memory.high (or
            `max`), user-<uid>.slice's memory.current and memory.high (or `max`), the
            live-agent count, MemAvailable in kB or `none`, then the host's signing key,
            one per line.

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
    current, high, plane_current, plane_high, agents, available_kb, signing_key = lines
    cap = None if high == "max" else int(high)
    plane_cap = None if plane_high == "max" else int(plane_high)
    available = None if available_kb == "none" else int(available_kb) * 1024
    return HostReading(
        host,
        cap,
        int(current),
        plane_cap,
        int(plane_current),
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
        ("fleet", reading.cap_bytes, reading.current_bytes),
        ("login-plane", reading.plane_cap_bytes, reading.plane_current_bytes),
    )
    rooms = {
        name: cap - current - reservation
        for name, cap, current in sides
        if cap is not None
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
        parts.append("%s: %s (%d live agents)" % (r.host, shown, r.live_agents))
    return "; ".join(parts)


def place(
    batches: Sequence[str],
    readings: Sequence[HostReading],
    pins: Mapping[str, str] | None = None,
    reservation: int = RESERVATION_BYTES,
    slots: Mapping[str, int] | None = None,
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
            if pin and r.host != pin:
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
