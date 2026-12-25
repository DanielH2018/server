"""Guards for the */10 health crons' boot grace (homelab-check-lib.sh `boot_grace_active`).

A cron that fires seconds after a boot evaluates a half-started cluster and sends a
healthchecks.io `/fail`, which alerts IMMEDIATELY — the check's own period and grace never get a
say. That is why the fix is a skipped run rather than a wider grace, and why it is guarded here:
the failure mode of a boot guard is silence, so nothing observes it working.

Measured boot-to-Ready on daniel-box is 5m18s (boot at 07:39:48, last pod Ready at 07:45:06)
against the 12-second head start of the */10 crons, which ran at 07:40:00. Without the guard,
`longhorn-backup-health` pages.

Each script is read as RENDERED text. The grace is a role default, so the source carries
`boot_grace_active {{ k3s_health_cron_boot_grace_s }}` and a guard matching that string holds
only while the call is spelled that way — a second variable, a filter, or a literal all leave it
matching nothing, which passes. The rendered call carries the number instead, which is
also the number `GRACE_S` is compared against above.
"""

import re

from _helpers import REPO
from _setup_render import component_check
from _shell_render import rendered_names_for, rendered_shell_text
from lib import yaml_fast
from lib.json_types import as_object
from lib.proc_testing import run
from lib.repo_paths import K3S_HOST_CHECKS_DEFAULTS

LIB = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"
K3S_DEFAULT_VALUES: dict = as_object(
    yaml_fast.safe_load(K3S_HOST_CHECKS_DEFAULTS.read_text()), "defaults/main.yml"
)

GRACE_S = K3S_DEFAULT_VALUES["k3s_health_cron_boot_grace_s"]

# The */10 crons the grace is derived against, and the daily ones it deliberately does not cover.
FREQUENT_SCRIPTS = ("longhorn-backup-health.sh.j2", "disk-health.sh.j2")
DAILY_SCRIPTS = ("etcd-token-drift.sh.j2",)

# Worst boot-to-Ready measured: 07:39:48 boot -> 07:45:06 last pod Ready.
WORST_BOOT_TO_READY_S = 318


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


def test_grace_covers_the_worst_observed_startup():
    # Below this the cron runs against a cluster still coming up.
    assert GRACE_S > WORST_BOOT_TO_READY_S


def test_every_named_script_is_one_the_harness_renders():
    """Non-vacuity: the two lists are hand-written, so a renamed script must fail by name.

    `rendered_shell_text` already fails on a name it cannot find, but only for a list that still
    has members. This names the whole census so a list emptied by a move fails here.
    """
    named = set(FREQUENT_SCRIPTS + DAILY_SCRIPTS)
    assert len(named) == 3, "the two script lists overlap or one has been emptied"
    missing = sorted(named - rendered_names_for("components", "k3s-host-checks"))
    assert missing == [], f"k3s-host-checks no longer ships: {missing}"


def test_the_frequent_crons_call_the_guard():
    for name in FREQUENT_SCRIPTS:
        text = rendered_shell_text("components", "k3s-host-checks", name)
        assert f"boot_grace_active {GRACE_S}" in text, (
            f"{name} feeds a /fail dead-man but does not skip its first post-boot run"
        )


def test_the_frequent_crons_skip_with_no_push_and_exit_clean():
    # A skipped run has no heartbeat to keep, so it must exit 0; the previous textfile stays and
    # DEADLINE_S covers the slot.
    for name in FREQUENT_SCRIPTS:
        text = rendered_shell_text("components", "k3s-host-checks", name)
        guard = text.index(f"if boot_grace_active {GRACE_S}")
        skip_block = text[guard : text.index("\nfi\n", guard)]
        assert "exit 0" in skip_block, name


def test_a_skipped_run_pings_no_healthchecks_slug():
    # Pinging a dead-man's success URL for a run that did not happen would hold the check green on
    # no evidence.
    for name in FREQUENT_SCRIPTS:
        text = rendered_shell_text("components", "k3s-host-checks", name)
        guard = text.index("if boot_grace_active")
        skip_block = text[guard : text.index("\nfi\n", guard)]
        assert "hc-ping" not in skip_block and "HC_" not in skip_block, (
            f"{name}: the skip path pings healthchecks.io for a run that did not happen"
        )


def test_the_daily_crons_do_not():
    # For a daily cron a skipped slot is a skipped DAY; their 1-hour graces already tolerate a late
    # run.
    for name in DAILY_SCRIPTS:
        text = rendered_shell_text("components", "k3s-host-checks", name)
        assert "boot_grace_active" not in text, (
            f"{name} runs daily — a boot skip costs a whole day of coverage"
        )
