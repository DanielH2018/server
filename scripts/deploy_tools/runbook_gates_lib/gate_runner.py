"""The runner and the shared verdicts behind every runbook `scripts/deploy_tools/runbook_gates.py` runs.

A runbook whose safety is step order lists its stop conditions as gates, and each runbook's
gates are one module beside this one. Every one of those modules has the same shape, and this
module is that shape written once:

  * A gate is a pure verdict function over what the cluster or the tree answered — it returns
    the offenders, and an empty list is a pass. Nothing in a verdict runs a process.
  * The runner calls the gates in the runbook's order, prints one line per gate, stops at the
    first failure, and returns the gate's NUMBER as the exit code. `EX_UNAVAILABLE` (69) is
    "could not look": no kubectl, no readable kubeconfig, the wrong cluster, or a list that
    returned nothing parseable. That is not a graded verdict, so it is not a gate number.
  * Every cluster read goes through `lib.kubectl` naming `CLUSTER`, so the identity check
    that guards `probe.py health` refuses a staging kubectl here too. `cluster_items` parses
    each object into a typed record as it is read, and a verdict takes only records.
  * A state directory that does not exist means "wrong host", never "clean": the drills'
    stamps live on the host that runs them, and reading an absent
    directory as a pass is the vacuous pass the gate exists to refuse (`stamp_dir_missing`).

The Longhorn volume verdict lives here because two runbooks share it — a degraded volume stops
a k3s upgrade and a Longhorn hop alike. A verdict one runbook owns stays in that runbook's
module.
"""

import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path as _Path
from typing import TextIO


from lib.cli_help import answer_help
from lib.exit_codes import USAGE_ERROR
from lib.k8s_objects import BackupTarget, LonghornVolume
from lib.kubectl import MissingKubectl, Tools, WrongCluster, kubectl_json

# The robustness allow-list is monitor-bridge's, shared rather than restated.
from lib import host_modules
from longhorn_robustness import unsafe_volumes as _unsafe_states

EX_UNAVAILABLE = 69
EX_USAGE = USAGE_ERROR

CLUSTER = "prod"

LONGHORN_NS = "longhorn-system"
VOLUMES_ARGS = ("-n", LONGHORN_NS, "get", "volumes.longhorn.io", "-o", "json")
TARGETS_ARGS = ("-n", LONGHORN_NS, "get", "backuptargets.longhorn.io", "-o", "json")


def unsafe_volumes(volumes: Sequence[LonghornVolume]) -> list[str]:
    """`name (robustness)` for every volume that lost redundancy.

    `longhorn_robustness.SAFE_ROBUSTNESS` is an allow-list, so a state nobody has heard of (a
    rename, a new value after a Longhorn bump) stops the procedure rather than passing it.
    """
    unsafe = _unsafe_states((volume.name, volume.robustness) for volume in volumes)
    return [
        f"{name} ({robustness or 'no robustness reported'})"
        for name, robustness in unsafe.items()
    ]


def unreachable_targets(
    targets: Sequence[BackupTarget], required: Sequence[str]
) -> list[str]:
    """Backup targets in `required` that are absent or unarmed, and armed ones not `available`.

    An armed target that is not available means the backups it holds cannot be listed, let
    alone restored. A disarmed target outside `required` is not an offender: disarming is the
    containment lever for a B2 cap spiral, and a runbook that does not need that target must
    not refuse on it.
    """
    seen = {target.name: target for target in targets}
    found = [f"{name} (no such backup target)" for name in required if name not in seen]
    for name, target in sorted(seen.items()):
        if target.url is None:
            if name in required:
                found.append(f"{name} (disarmed: backupTargetURL is empty)")
            continue
        if not target.available:
            found.append(f"{name} (armed, available=False)")
    return found


def stamp_dir_missing(state_dir: str | os.PathLike, host_hint: str) -> list[str]:
    """The one offender an absent state directory produces, or an empty list when it exists."""
    state_dir = _Path(state_dir)
    if state_dir.is_dir():
        return []
    return [f"<{state_dir} is not a directory — run this on {host_hint}>"]


# ── the runner ──────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Gate:
    number: int
    title: str
    check: Callable[..., list[str]]


class Unreadable(RuntimeError):
    """A gate's source returned nothing parseable — the gate could not look, so it is not graded.

    `cluster` says whether that source was a kubectl read. The runner prefixes a cluster read's
    message with "cannot ask the cluster"; a local read, such as a drill's stamp, prints its
    own message, which names the file.
    """

    def __init__(self, message: str, *, cluster: bool = True) -> None:
        super().__init__(message)
        self.cluster = cluster


def cluster_doc(tools: Tools, args: Sequence[str]) -> Mapping:
    """The one object `kubectl <args> -o json` printed for `CLUSTER`.

    Raises:
        Unreadable: kubectl failed or printed no JSON object.
    """
    doc = kubectl_json(CLUSTER, *args, tools=tools)
    if doc is None:
        raise Unreadable(f"`kubectl {' '.join(args)}` returned no document")
    return doc


def cluster_items[T](
    tools: Tools, args: Sequence[str], parse: Callable[[Mapping], T]
) -> list[T]:
    """Each entry of the list `kubectl <args> -o json` printed for `CLUSTER`, as `parse` reads it.

    Raises:
        Unreadable: kubectl failed or printed no JSON object.
    """
    items = cluster_doc(tools, args).get("items") or []
    return [parse(item) for item in items]


def run_gates(
    gates: Sequence[Gate], runbook: str, *context, out: TextIO = sys.stdout
) -> int:
    """Run `gates` in order with `context` as each check's arguments; return the exit code.

    Prints one line per gate. The first failing gate's offenders are printed under it, and its
    number is the return value; `EX_UNAVAILABLE` when a gate could not read its source.
    """
    for gate in gates:
        try:
            offenders = gate.check(*context)
        except (WrongCluster, MissingKubectl, Unreadable) as exc:
            reason = (
                str(exc)
                if isinstance(exc, Unreadable) and not exc.cluster
                else f"cannot ask the cluster — {exc}"
            )
            print(f"gate {gate.number} ({gate.title}): {reason}", file=out)
            return EX_UNAVAILABLE
        if offenders:
            print(f"gate {gate.number} FAILED — {gate.title}:", file=out)
            for offender in offenders:
                print(f"  {offender}", file=out)
            print(f"stop: gate {gate.number} is a stop condition ({runbook})", file=out)
            return gate.number
        print(f"gate {gate.number} ok — {gate.title}", file=out)
    print(f"all {len(gates)} gates passed", file=out)
    return 0


def cli(
    doc: str, argv: list[str] | None, run: Callable[..., int], *, takes: int = 0
) -> int:
    """The `main` every runbook module shares: the wrong argument count prints `doc`.

    `takes` is how many positional arguments the runbook's own invocation carries — 0 for a
    script whose gates read only the host and the cluster, 1 for the etcd restore gates,
    where the snapshot name is the subject gate 3 grades. An argument starting with `-` is a
    flag, and no gate script has one, so it is usage rather than a positional.

    `--help` is the exception, and it comes first: these scripts printed `doc` on stderr and
    exited 64 for it, so asking one of the five what it gates read as a usage error.
    """
    argv = sys.argv[1:] if argv is None else argv
    answer_help(doc, argv)
    if len(argv) != takes or any(arg.startswith("-") for arg in argv):
        print(doc, file=sys.stderr)
        return EX_USAGE
    return run(*argv)
