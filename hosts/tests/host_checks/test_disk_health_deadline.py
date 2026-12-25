"""disk-health's schedule and deadline leave room for a boot, and page before the dead-man does.

`host_checks.component_checks` derives the deadline from the schedule, so what is left to hold is
how the two compare with values written elsewhere:

1. the deadline exceeds one period plus the boot grace, so a skipped post-boot slot cannot age the
   file past it;
2. it is at most the Healthchecks.io slug's timeout plus grace, so Prometheus pages no later
   than the dead-man does.

Run: uv run pytest hosts/tests/host_checks/test_disk_health_deadline.py
"""

import re

from _setup_render import component_check
from lib.estate import role_defaults
from lib.repo_paths import K3S_HOST_CHECKS, K8S_ROLES

BRIDGE = role_defaults(K8S_ROLES / "monitor-bridge")
GRACE_S = role_defaults(K3S_HOST_CHECKS)["k3s_health_cron_boot_grace_s"]
SLUG = "daniel-box-disk-health"


def _hc_budget_s() -> int:
    """The slug's timeout plus grace in monitor_bridge_healthchecks_expected."""
    [row] = [
        r for r in BRIDGE["monitor_bridge_healthchecks_expected"] if r["slug"] == SLUG
    ]
    return row["timeout"] + row["grace"]


def _violations(on_calendar: str, deadline: int) -> list[str]:
    """Every relation `deadline` breaks for a timer at `on_calendar`; empty when both hold."""
    every = re.fullmatch(r"\*:00/(\d+)", on_calendar)
    assert every, f"{on_calendar} does not repeat every N minutes"
    period = int(every.group(1)) * 60
    found = []
    if deadline <= period + GRACE_S:
        found.append(
            f"{deadline} does not exceed one period plus the {GRACE_S}s boot grace"
        )
    if deadline > _hc_budget_s():
        found.append(f"{deadline} exceeds {SLUG}'s timeout + grace ({_hc_budget_s()}s)")
    return found


def test_the_entry_meets_both_relations_is_clean():
    entry = component_check("k3s-host-checks", "disk-health")
    assert _violations(entry["on_calendar"], entry["deadline_s"]) == []


def test_a_cadence_the_dead_man_would_beat_is_flagged():
    # Every 30 minutes derives 3900s.
    assert _violations("*:00/30", 3900) == [
        f"3900 exceeds {SLUG}'s timeout + grace ({_hc_budget_s()}s)"
    ]


def test_a_deadline_a_skipped_slot_would_break_is_flagged():
    assert _violations("*:00/10", 900) == [
        f"900 does not exceed one period plus the {GRACE_S}s boot grace"
    ]
