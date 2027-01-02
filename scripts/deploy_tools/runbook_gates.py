#!/usr/bin/env python3
"""Run one runbook's stop conditions in order, exit code naming the first failure.

A runbook whose safety is step order lists its stop conditions as gates. Each runbook's gates
are one module in runbook_gates_lib/ beside this file, and this entry point runs the one its
first argument names. `--list` prints every runbook. `runbook_gates.py <runbook> --help`
prints that runbook's gates, exit codes and arguments. `land.sh` runs `longhorn-upgrade` or
`metallb-upgrade` before it merges a forward-only pin bump (`land_lib/pin_gate.py`).

Exit codes:
  0      every gate run passed
  1..N   the first gate that failed, by the number the runbook gives it
  64     usage, including a missing or unknown runbook
  69     the cluster could not be asked

Usage:
    uv run python scripts/deploy_tools/runbook_gates.py --list
    uv run python scripts/deploy_tools/runbook_gates.py <runbook> [arguments]
"""

import importlib
import sys


from lib.cli_help import HELP_FLAGS
from lib.exit_codes import USAGE_ERROR

LIB = "deploy_tools.runbook_gates_lib"


# Each runbook, its module under `LIB`, and where the runbook is. Names only: `main` imports the one
# module it runs. The daily etcd check runs `etcd-restore --gate 3` under `uv run --no-project`
# when the checkout has no `.venv`, so only the stdlib is there, and `longhorn-upgrade` and
# `pinned-rotation` import `lib.yaml_fast`, which needs PyYAML.
RUNBOOKS = (
    (
        "etcd-restore",
        "etcd_restore",
        "docs/recovery/k3s-etcd-restore.md, before `systemctl stop k3s`",
    ),
    (
        "k3s-upgrade",
        "k3s_upgrade",
        "docs/recovery/upgrades/k3s-upgrade.md, before the k3s version bump",
    ),
    (
        "longhorn-dr",
        "longhorn_dr",
        "docs/recovery/longhorn-disaster-recovery.md, before the first restore",
    ),
    (
        "longhorn-upgrade",
        "longhorn_upgrade",
        "docs/recovery/upgrades/longhorn-upgrade.md, before the Longhorn hop",
    ),
    (
        "metallb-upgrade",
        "metallb_upgrade",
        "a MetalLB pin bump, before land.sh merges it",
    ),
    (
        "pinned-rotation",
        "pinned_rotation",
        "docs/deploy/secret-rotation.md's pinned-secret procedure, before `change-key`",
    ),
)


def _listing() -> list[str]:
    width = max(len(name) for name, _, _ in RUNBOOKS)
    return [f"{name:<{width}}  {where}" for name, _, where in RUNBOOKS]


def main(argv: list[str] | None = None) -> int:
    """Run the runbook `argv[0]` names with the rest of `argv`, and return its exit code."""
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--list"]:
        print("\n".join(_listing()))
        return 0
    if argv[:1] and argv[0] in HELP_FLAGS:
        print((__doc__ or "").strip())
        return 0
    module = next((m for name, m, _ in RUNBOOKS if argv[:1] == [name]), None)
    if module is None:
        if argv:
            print(f"unknown runbook: {argv[0]}", file=sys.stderr)
        print((__doc__ or "").strip(), file=sys.stderr)
        print("\nRunbooks:\n  " + "\n  ".join(_listing()), file=sys.stderr)
        return USAGE_ERROR
    return importlib.import_module(f"{LIB}.{module}").main(argv[1:])


if __name__ == "__main__":
    sys.exit(main())
