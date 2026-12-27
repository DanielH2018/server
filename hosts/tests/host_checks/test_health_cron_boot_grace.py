"""Guards for the */10 health crons' boot grace (homelab-check-lib.sh `boot_grace_active`).

A cron that fires seconds after a boot evaluates a half-started cluster and sends a
healthchecks.io `/fail`, which alerts IMMEDIATELY — the check's own period and grace never get a
say. That is why the fix is a skipped run rather than a wider grace, and why it is guarded here:
the failure mode of a boot guard is silence, so nothing observes it working.

Measured boot-to-Ready on daniel-box is 5m18s (boot at 07:39:48, last pod Ready at 07:45:06)
against the 12-second head start of the */10 crons, which ran at 07:40:00. Without the guard,
`longhorn-backup-health` pages.

The scripts' own boot-grace runs are in test_disk_health_textfile.py and
hosts/tests/k3s/test_k3s_cron_textfiles.py.
"""

import re

from _helpers import REPO
from _setup_render import component_check
from _shell_render import rendered_shell_text
from lib import yaml_fast
from lib.json_types import as_object
from lib.proc_testing import run
from lib.repo_paths import K3S_HOST_CHECKS_DEFAULTS

LIB = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"
K3S_DEFAULT_VALUES: dict = as_object(
    yaml_fast.safe_load(K3S_HOST_CHECKS_DEFAULTS.read_text()), "defaults/main.yml"
)

GRACE_S = K3S_DEFAULT_VALUES["k3s_health_cron_boot_grace_s"]


def _run_guard(uptime: str, grace: int) -> int:
    """Exit status of `boot_grace_active` with /proc/uptime stubbed to `uptime`.

    The function reads the clock through an unqualified `cut`, so a shell function of that name
    shadows the binary — which lets the real production code run against a controlled uptime
    instead of a copy of its logic.
    """
    script = f"""
    source {LIB}
    cut() {{ {uptime}; }}
    boot_grace_active {grace}
    """
    return run(["bash", "-c", script]).returncode


def test_guard_skips_the_run_just_after_boot():
    # ACCEPT: 12s of uptime is the measured case — the cron must not run.
    assert _run_guard("echo 12", GRACE_S) == 0


def test_guard_lets_the_run_proceed_once_the_grace_has_passed():
    # REJECT half: a guard that always skipped would look identical from the passing side and
    # silence these crons permanently.
    assert _run_guard(f"echo {GRACE_S + 1}", GRACE_S) != 0


def test_guard_fails_open_when_the_clock_is_unreadable():
    # A guard that cannot read /proc/uptime must run the check, not suppress it forever.
    assert _run_guard("return 1", GRACE_S) != 0
    assert _run_guard("echo ''", GRACE_S) != 0


def test_grace_is_shorter_than_the_cron_interval():
    # The dead-men's graces are sized for a single missed slot, which holds only while the guard
    # cannot span two.
    for check in ("longhorn-backup-health", "disk-health"):
        schedule = component_check("k3s-host-checks", check)["on_calendar"]
        every = re.fullmatch(r"\*:00/(\d+)", schedule)
        assert every, f"{check}: {schedule} does not repeat every N minutes"
        period = int(every.group(1)) * 60
        assert GRACE_S < period, (
            f"{check} runs every {period}s; a {GRACE_S}s grace can skip two slots"
        )


def test_a_skipped_run_pings_no_healthchecks_slug():
    """A ping for a run that did not happen would hold the off-site dead-man green.

    disk-health's half is a run, in test_disk_health_textfile.py.
    """
    text = rendered_shell_text(
        "components", "k3s-host-checks", "longhorn-backup-health.sh.j2"
    )
    skip_end = text.index("\nfi\n", text.index("if boot_grace_active"))
    code = [li for li in text[:skip_end].splitlines() if not li.startswith("#")]
    assert not [li for li in code if "curl" in li or "hc-ping" in li or "HC_" in li]
