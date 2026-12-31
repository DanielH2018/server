"""The Pi's SD-card and journal heartbeats write their verdict to a homelab_check_* textfile.

ADR-0026 records the decision. `CheckFailed` and `CheckNotReporting` page from the file.

Run: uv run pytest hosts/tests/pi/test_pi_heartbeat_textfiles.py
"""

import pytest
from _pi_health import run_script, run_sd_health, textfile


@pytest.mark.parametrize(
    ("counter", "word", "success"),
    [("0", "up", 1), ("3", "down", 0)],
    ids=["clean-card", "climbing-error-count"],
)
def test_the_sd_verdict_reaches_the_textfile(tmp_path, counter, word, success):
    status, _ = run_sd_health(tmp_path, counter)

    assert status == word
    assert textfile(tmp_path, "pi-sd-health")["homelab_check_success"] == success


# `date +%s` answers $STUB_NOW; every other form runs the real date.
DATE_STUB = """\
#!/usr/bin/env bash
if [ "$*" = "+%s" ]; then echo "$STUB_NOW"; else exec /usr/bin/date "$@"; fi
"""


def test_the_journal_heartbeat_writes_on_a_five_minute_slot(tmp_path):
    now = 1_765_000_200  # a multiple of 300

    series, _ = run_script(
        "pi-journal-warnings-health",
        tmp_path,
        env={"STUB_NOW": str(now)},
        date=DATE_STUB,
    )

    assert series["homelab_check_success"] == 1
    assert series["homelab_check_last_run_timestamp_seconds"] == now
