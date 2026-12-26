#!/usr/bin/env python3
"""The container case for a held host, which installs each newer version once.

`scripts/validate/host_package_cases.py` runs it with its other cases. The `failing` fixture
enables a unit that cannot start, so reconcile fails and the updater holds the host. The case:

  * installs a good version, then upgrades to a failing one, which holds the host;
  * runs the updater again with nothing newer published, which starts no reconcile;
  * publishes a second failing version, which is tried once and leaves the host held;
  * publishes a good version in an index past its `Valid-Until`, which installs nothing;
  * publishes the good version properly, which reconciles and clears the hold.
"""

from datetime import UTC, datetime, timedelta

from validate.validate_lib.host_container import (
    HOLD,
    PROM,
    CaseRun,
    Container,
    expect,
)
from validate.validate_lib.host_fixtures import (
    HOST_PKG,
    UPDATER,
    build,
    render_fixture,
)

NAME = "a held host installs each newer version once"
FAILING_UNIT = "homelab-fixture-failing.service"


def run(cases: CaseRun) -> None:
    """Boot a container, run the case, and record the verdict on `cases`."""
    head = cases.versions["updater-head"]
    out = cases.work / "build" / "hold"
    failing = render_fixture("failing", out / "failing")
    good = render_fixture("head", out / "good")
    for label, rendered, suffix in (
        ("failing-1", failing, 5),
        ("failing-2", failing, 6),
        ("fixed", good, 7),
    ):
        cases.add(label, build(rendered, f"{head}.{suffix}", out / f"{label}-deb"))
    c = cases.boot("hold")
    if c is None:
        return
    try:
        cases.case(c, NAME, lambda: _body(cases, c))
    finally:
        c.remove()


def _body(cases: CaseRun, c: Container) -> None:
    updater = "updater-head"

    def expect_held(host: str, installed: str) -> None:
        want = (
            f"{UPDATER} {cases.versions[updater]}\n{HOST_PKG} {cases.versions[host]}\n"
        )
        hold = c.read(HOLD)
        expect(hold == want, f"{HOLD} holds {hold!r}, not {want!r}")
        cases.expect_installed(c, updater, installed)
        expect(_reconcile_ok(c) == "0", f"{PROM} does not report the hold")

    def expect_no_retry() -> None:
        before = _reconcile_run(c)
        status = c.run_updater()
        expect(status == 0, f"the held run exited {status}")
        expect(_reconcile_run(c) == before, "the held run started reconcile again")

    cases.serving(updater, "host-head")
    status = c.bootstrap(cases.debs[updater].name)
    expect(status == 0, f"the first run exited {status}")

    cases.serving(updater, "host-head", "failing-1")
    status = c.run_updater()
    expect(status == 1, f"the run on the first failing version exited {status}")
    state = c.active(FAILING_UNIT)
    expect(
        state == "failed", f"{FAILING_UNIT} is {state}, so it did not fail reconcile"
    )
    expect_held("failing-1", installed="failing-1")
    expect_no_retry()

    cases.serving(updater, "failing-1", "failing-2")
    status = c.run_updater()
    expect(status == 1, f"the run on the second failing version exited {status}")
    expect_held("failing-2", installed="failing-2")
    expect_no_retry()

    past = datetime.now(UTC) - timedelta(hours=1)
    cases.serving(updater, "failing-2", "fixed", valid_until=past)
    status = c.run_updater()
    expect(status == 1, f"the run against an expired index exited {status}")
    expect_held("failing-2", installed="failing-2")

    cases.serving(updater, "failing-2", "fixed")
    status = c.run_updater()
    expect(status == 0, f"the run on the fixed version exited {status}")
    expect(not c.exists(HOLD), f"{HOLD} is still there after a good reconcile")
    cases.expect_installed(c, updater, "fixed")
    cases.expect_reconciled(c, updater, "fixed")
    expect(_reconcile_ok(c) == "1", f"{PROM} still reports the hold")


def _reconcile_run(c: Container) -> str:
    return c.ok("systemctl show -P InvocationID homelab-reconcile.service")


def _reconcile_ok(c: Container) -> str:
    for line in c.read(PROM).splitlines():
        if line.startswith("homelab_host_reconcile_ok{"):
            return line.rsplit(" ", 1)[1]
    return ""
