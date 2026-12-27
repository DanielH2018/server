#!/usr/bin/env python3
"""The container case for renaming a host, whose updater then installs the other name's package.

`scripts/validate/host_package_cases.py` runs it. The updater installs `homelab-$(hostname)`, so
a new hostname is the whole switch. Each package names the other in `replaces:`, so dpkg hands the
files over and the old package disappears with no `prerm remove`, which would stop its units.
"""

from validate.validate_lib import secrets_case
from validate.validate_lib.host_container import PROM, CaseRun, Container, expect
from validate.validate_lib.host_fixtures import (
    DISARMED_TIMER,
    HOST,
    HOST_PKG,
    RENAMED,
    UPDATER,
)

DPKG_LOG = "/var/log/dpkg.log"


def _rename(cases: CaseRun, c: Container, name: str, label: str) -> None:
    """Rename `c` to `name`, run its updater, and expect `label`'s package in place of the old."""
    c.ok(f"hostname {name}")
    status = c.run_updater()
    expect(status == 0, f"the updater exited {status} on {name}")
    rows = c.ok(
        "dpkg-query -W -f '${db:Status-Abbrev}${Package} ${Version}\\n' 'homelab-*'"
    )
    installed = {row[3:] for row in rows.splitlines() if row.startswith("ii ")}
    want = {
        f"{UPDATER} {cases.versions['updater-head']}",
        f"homelab-{name} {cases.versions[label]}",
        *(f"homelab-tools {cases.versions[tool]}" for tool in cases.tools),
    }
    expect(installed == want, f"dpkg holds {installed} on {name}, not {want}")
    removed = [
        line for line in c.read(DPKG_LOG).splitlines() if " remove homelab-" in line
    ]
    expect(not removed, f"dpkg ran a removal: {removed}")
    expect(
        f'homelab_host_reconcile_ok{{host="{name}"}} 1' in c.read(PROM),
        f"{PROM} reports no reconcile for {name}",
    )
    hosts = c.read("/etc/hosts").splitlines()
    expect(f"127.0.1.1 {name}" in hosts, f"/etc/hosts does not name {name}: {hosts}")
    expect(c.exists("/etc/resolv.conf"), "the swap dropped /etc/resolv.conf")
    state = c.active(DISARMED_TIMER)
    expect(state == "active", f"{DISARMED_TIMER} is {state} on {name}")


def run(cases: CaseRun) -> None:
    """Boot a container, run the case, and record the verdict on `cases`."""
    c = cases.boot("rename")
    if c is None:
        return

    def body() -> None:
        secrets_case.seal_pi(cases, c)
        debs = " ".join(
            f"/srv/debs/{cases.debs[label].name}"
            for label in ("updater-head", "pi-head", *cases.tools)
        )
        c.ok(f"DEBIAN_FRONTEND=noninteractive apt-get install -y {debs}")
        c.ok("systemctl start homelab-reconcile.service")
        cases.expect_reconciled(c, "updater-head", "pi-head")
        cases.serving("updater-head", "pi-head", "pi-renamed", *cases.tools)
        _rename(cases, c, RENAMED, "pi-renamed")
        _rename(cases, c, HOST, "pi-head")

    try:
        cases.case(
            c, f"rename a host from {HOST_PKG} to homelab-{RENAMED} and back", body
        )
    finally:
        c.remove()
