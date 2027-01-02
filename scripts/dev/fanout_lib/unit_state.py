"""The read of a batch's systemd unit state, which rides a connection another read opened.

`place read` makes one ssh call per host for headroom, and this read makes no call of its own.
`transport.read_host` appends it to the headroom command when a host holds uncleaned batches,
behind `MARKER` so the headroom parse never sees it.

This module also holds the command that stops a unit, and `throttled_note`, which reads the memory
properties the command adds. Deciding whether a unit has stopped stays with
`status.parse_status`, which is what `place status` uses, so the two cannot disagree about it.
"""

from collections.abc import Sequence


from dev.fanout_lib.manifest import Batch

# Cannot start with `=== ` (each batch's block) and no signing-key line begins with `--- `.
MARKER = "--- unit states"
PRESSURE_PROP = "MemoryPressureFull"
# A unit over its MemoryHigh with nothing left to reclaim stalls every task in the kernel's
# throttle, and nothing OOM-kills it. A healthy batch's full memory pressure is near zero.
THROTTLED_PRESSURE = 50.0
# What a reader names a running batch `throttled_note` judges stalled; it is not a `BatchState`.
THROTTLED = "throttled"
GIB = 1024**3
CGROUP_ROOT = "/sys/fs/cgroup"
# What `stop_command` exits with for a unit that has already ended.
UNIT_NOT_LOADED = 5


def stop_command(unit: str) -> str:
    return f"systemctl --user stop {unit}"


def unit_props_command(b: Batch, cgroup_root: str = CGROUP_ROOT) -> str:
    """The block for one batch: its id header, the unit properties, then `PRESSURE_PROP`.

    `PRESSURE_PROP` is the `full avg60` of the unit cgroup's `memory.pressure`: the percentage
    of time, averaged over about the last minute, in which every task in the unit stalled on
    memory. It is absent for a unit with no cgroup, and on a host without PSI.
    """
    return (
        f"echo '=== {b.batch}'; "
        f"systemctl --user show {b.unit} -p ActiveState -p Result -p ExecMainStatus "
        "-p MemoryCurrent -p MemoryHigh -p MemoryMax; "
        f"cg=$(systemctl --user show -p ControlGroup --value {b.unit}); "
        f'[ -z "$cg" ] || awk \'$1 == "full" {{ sub(/avg60=/, "", $3); '
        f'print "{PRESSURE_PROP}=" $3 }}\' "{cgroup_root}$cg/memory.pressure" 2>/dev/null'
    )


def appended_command(batches: Sequence[Batch]) -> str:
    """What follows the headroom command to read `batches`' units, or "" for none.

    Ends in `true` because `read_host` accepts only exit status 0 or 1 from the whole command,
    and a failed `systemctl` must not turn a good headroom reading into an unreadable host.
    """
    if not batches:
        return ""
    reads = "; ".join(unit_props_command(b) for b in batches)
    return f"; echo '{MARKER}'; {reads}; true"


def split_reply(stdout: str) -> tuple[str, str]:
    """`stdout` as (headroom reply, unit blocks); the blocks are empty when no marker came."""
    head, _, units = stdout.partition(f"\n{MARKER}\n")
    return head, units


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def throttled_note(b: Batch, props: dict[str, str]) -> str:
    """The note for `b`'s running unit when `props` show it stalled over its MemoryHigh, or "".

    Stalled means `MemoryCurrent` above `MemoryHigh` and `PRESSURE_PROP` at or above
    `THROTTLED_PRESSURE`. The note names the command, and the host to run it on, that raises
    the unit's MemoryHigh to its MemoryMax.
    """
    current = _number(props.get("MemoryCurrent", ""))
    high = _number(props.get("MemoryHigh", ""))
    pressure = _number(props.get(PRESSURE_PROP, ""))
    if current is None or high is None or pressure is None:
        return ""
    if current <= high or pressure < THROTTLED_PRESSURE:
        return ""
    return (
        f"throttled: {current / GIB:.2f} GiB over its MemoryHigh of {high / GIB:.2f} GiB, "
        f"full memory pressure {pressure:.0f}%; on {b.login} run `systemctl --user "
        f"set-property --runtime {b.unit} MemoryHigh={props.get('MemoryMax') or 'infinity'}` "
        "or stop the batch"
    )
