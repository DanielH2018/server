#!/usr/bin/env python3
"""The Pi's verdict heartbeats write a homelab_check_* textfile and push nothing (M6 B5).

ADR-0026 records the decision. Pi-sd-health writes `<check>.prom` through homelab-check-lib.sh,
so the rules in `pi-checks.yaml` page for it. pi-watchdog-health and pi-audit-health follow the same
contract, and test_pi_watchdog_alert.py and test_pi_audit_health.py run them. Each case here runs the rendered script through
`_pi_health` against stubs, with the role's check library and `TEXTFILE_DIR` pointed at a temp
directory.

Two properties:

- the file carries success 1 for an up verdict and 0 for a down one;
- the rendered script holds no Kuma push, token read or push-library source.

`hosts/tests/host_checks/test_rule_deadline_literals.py` holds the rules' deadline literals to
the DEADLINE_S each script renders.

Run: uv run pytest hosts/tests/pi/test_pi_heartbeat_textfiles.py
"""

from _pi_health import render, run, textfile
from lib.proc_testing import fake_bin
from lib.proc_testing import run as launch


def test_a_healthy_sd_cycle_writes_success_one(tmp_path):
    status, _, _ = run("pi-sd-health", tmp_path, counter="0")

    assert status == "up"
    assert textfile(tmp_path, "pi-sd-health")["homelab_check_success"] == 1


def test_a_climbing_error_count_writes_success_zero(tmp_path):
    status, _, _ = run("pi-sd-health", tmp_path, counter="3")

    assert status == "down"
    assert textfile(tmp_path, "pi-sd-health")["homelab_check_success"] == 0


# `date +%s` answers $STUB_NOW; every other form runs the real date.
DATE_STUB = """\
#!/usr/bin/env bash
if [ "$*" = "+%s" ]; then echo "$STUB_NOW"; else exec /usr/bin/date "$@"; fi
"""


def run_journal_heartbeat(tmp_path, now: int) -> dict[str, float]:
    """Run pi-journal-warnings-health with the clock at `now`; return the textfile it wrote."""
    script, _ = render("pi-journal-warnings-health", tmp_path)
    textfiles = tmp_path / "textfile"
    textfiles.mkdir(exist_ok=True)
    launch(
        ["bash", str(script)],
        check=True,
        stub_bin=fake_bin(tmp_path / "bin", date=DATE_STUB),
        env={
            "PATH": "/usr/bin:/bin",
            "STUB_NOW": str(now),
            "TEXTFILE_DIR": str(textfiles),
        },
    )
    return textfile(tmp_path, "pi-journal-warnings-health")


def test_the_journal_heartbeat_writes_on_a_five_minute_slot(tmp_path):
    now = 1_765_000_200  # a multiple of 300

    series = run_journal_heartbeat(tmp_path, now)

    assert series["homelab_check_success"] == 1
    assert series["homelab_check_last_run_timestamp_seconds"] == now


def test_the_journal_heartbeat_writes_nothing_between_slots(tmp_path):
    assert run_journal_heartbeat(tmp_path, 1_765_000_200 + 60) == {}
