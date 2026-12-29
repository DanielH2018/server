"""monitor-bridge's run loop — one full check cycle, gates first.

Stdlib only (runs on python:3.15-alpine with no extra deps). Each check returns
(ok: bool, msg: str), and the exporter records the verdict as the row's
`homelab_check_success` gauge, which the rules in observability's `bridge-exporter.yaml` page
on.

This module holds `run_once`, the gate tables it reads and the two helpers it calls. The
registry is `registry.py`, which orders the two gate rows first and gives every `Check` the
`gate` its table row names. The command line and `main()` are `cli.py` — which is what the
Deployment runs (`python /app/cli.py`). Configuration is a frozen `Config` `main()` builds once
and threads down; see this role's CLAUDE.md, *Configuration is a parameter, not a module global*.

A name the suite patches is read QUALIFIED from the module that binds it — `bridge.common.log`
— never from-imported, because a from-import copies the value in at import time and never sees
the patch. Nothing here is a module table any more: the checks arrive as the `checks` argument
and the queries through `src`, so a test states them instead of patching them. Enforced by
tests/services/monitor_bridge/test_bridge_patch_boundary.py.

Design: docs/monitoring/observability/monitor-bridge-internals.md.

Usage:

    python /app/cli.py [--once]

This module is a library, not the entry point. Running `check.py` directly prints a pointer
to `cli.py` on stderr and exits 2. `-h` and `--help` print this text and exit 0.
"""

import time

import bridge.common
from bridge.config import Config
from bridge.sources import Sources
from bridge.types import Check, CheckFn, CheckResult, VerdictRecorder

# Checks whose `up` line is logged every cycle, because something reads it as data. The
# Longhorn Storage dashboard's B2 and R2 panels regex their figures out of b2_storage's
# "B2 storage ..." and r2_usage's "R2 month-to-date: ..." messages in this container's log;
# quiet either line and its panels go blank.
# ENFORCED: tests/bridge_core/test_check.py::test_every_dashboard_parsed_check_is_logged_when_up.
LOGGED_WHEN_UP = frozenset({"b2_storage", "r2_usage"})

# A key is also how `run_once` tells a gate row from any other. A skipped dependent's body is not
# called and its gauge reads 0.
# No Prometheus gate: the Watchdog pages a dead Prometheus, which cannot evaluate a rule either.
GATE_SKIP = {
    "b2_reachable": "skipped — B2 unreachable (see B2Unreachable)",
    "wan_reachable": "skipped — WAN unreachable (see WANUnreachable)",
}


def check_enabled(name: str, only: frozenset[str], skip: frozenset[str]) -> bool:
    """Is `name` enabled under the CHECKS_ONLY/CHECKS_SKIP filter?

    Args:
      name: The check name to test.
      only: The enable-exactly-this-set filter. Empty enables everything.
      skip: The names to drop.
    """
    if only and name not in only:
        return False
    return name not in skip


def _evaluate(cfg: Config, src: Sources, name: str, fn: CheckFn) -> CheckResult:
    """Runs one check, converting an unreachable source/metric into a descriptive `down`.

    Keeps the loop alive instead of letting an unreachable source or metric raise and
    kill it.
    """
    try:
        return CheckResult.of(fn(cfg, src))
    except Exception as e:  # an unreachable source/metric must not kill the loop
        return CheckResult(False, "%s check error: %s" % (name, e))


def run_once(
    cfg: Config,
    src: Sources,
    checks: list[Check],
    only: frozenset[str] | None = None,
    export: VerdictRecorder | None = None,
) -> None:
    """Runs one full check cycle: every enabled check, the two gate rows first.

    `checks` arrives in the order `registry.build_checks` returns it, the gate rows first. A row
    whose `gate` names a gate row that read down this cycle is not run: its gauge reads 0 and
    Alertmanager's inhibit rule holds its page behind the gate's. Every other row is evaluated and
    logged.

    Args:
      cfg: The frozen config `main()` built — the ONLY source of configuration in a cycle.
      src: The `Sources` `main()` built — every Prometheus, Loki and HTTP query a gate or a
        check body sends goes through it. A test hands in a fake holding canned answers.
      checks: The registry to evaluate, as `registry.build_checks()` returns it. A parameter
        rather than a module table so a test hands in the entries it means. A gate row must
        come before the rows that name it; a gate the filter disables, or one absent from the
        list, reads as up.
      only: The enable-exactly-this-set filter `--check` builds. None reads cfg.CHECKS_ONLY,
        which is what the pod runs with, so it must reach EVERY check_enabled call below — a
        filter validated in main() and not passed here would print an enabled count it does
        not honour.
      export: Where each enabled row's verdict is recorded for Prometheus. A row skipped by a
        gate records 0 and its body is not called. Any other row records
        `_evaluate`'s verdict, and a down row its result's `details` as well. None records nothing, which is every caller but the looping pod.
    """
    only = cfg.CHECKS_ONLY if only is None else only
    skip = cfg.CHECKS_SKIP
    # A routine verdict is logged only on a narrowed run; ~50 OK lines per cycle would bury DOWN
    # ones. A SKIP line is counted, not logged, since its gate's DOWN line says it.
    log_all = bool(only)
    counts = {"up": 0, "down": 0, "skipped": 0}
    down_gates: set[str] = set()

    for entry in checks:
        name = entry.name
        if not check_enabled(name, only, skip):
            continue
        exported = False
        details: tuple[str, ...] = ()
        # DECIDED: the gate skip stays in the bridge, ahead of the body, though Alertmanager
        # owns the paging suppression. A rule cannot stop a call, and B2 bills each call it answers
        # with a cap denial.
        if entry.gate in down_gates:
            ok, msg = True, GATE_SKIP[entry.gate]
            if log_all:
                bridge.common.log("SKIP", name, "-", msg)
        else:
            result = _evaluate(cfg, src, name, entry.fn)
            ok, msg = result
            exported = ok
            if not ok:
                details = result.details
            if name in GATE_SKIP and not ok:
                down_gates.add(name)
            noted = "streak" in msg or "never pinged" in msg
            if log_all or not ok or noted or name in LOGGED_WHEN_UP:
                bridge.common.log("OK  " if ok else "DOWN", name, "-", msg)
        if export is not None:
            export.record(name, exported, time.time(), details)
        if msg.startswith("skipped"):
            counts["skipped"] += 1
        else:
            counts["up" if ok else "down"] += 1
    bridge.common.log(
        "CYCLE",
        "%(up)d up, %(down)d down, %(skipped)d skipped" % counts,
        "- run with --check <name> to log every verdict",
    )


if __name__ == "__main__":
    # `python check.py --once` is what stale runbooks still run; without this it exits 0 having
    # printed nothing, which reads as a clean run.
    import os
    import sys

    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print((__doc__ or "").strip())
        sys.exit(0)

    print("the entry point is cli.py — run `python cli.py` instead", file=sys.stderr)
    sys.exit(os.EX_USAGE)
