"""Tests for scripts/docs/reference/crons.py.

Run: uv run pytest scripts/docs/tests/test_gen_reference_crons.py
"""

import re

from docs.reference import crons as g


def test_a_pipe_in_a_cell_stays_in_its_cell():
    fields = ("name", "schedule", "user", "description", "source")
    out = g.render_markdown([dict.fromkeys(fields, "x") | {"host": "a | b"}])
    row = next(line for line in out.splitlines() if line.startswith("| x"))
    cells = re.split(r"(?<!\\)\|", row)[1:-1]
    assert len(cells) == 6


def test_the_live_page_lists_a_packaged_timer(tmp_path):
    """A named member: an empty read of the packages fails here."""
    out = tmp_path / "crons.md"
    assert g.main(["--out", str(out)]) == 0
    page = out.read_text()
    assert (
        "| homelab-docs-refresh.timer | `OnCalendar=*-*-* 06,18:17:00` | daniel-box |"
        in page
    )
    assert "| Regenerate the docs, rebuild the site and publish the diff" in page


def test_the_cluster_table_lists_a_cronjob_and_a_longhorn_recurring_job():
    """Named members, one of each kind: a builder the scan stops rendering fails here."""
    rows = {r["name"]: r for r in g.build_cluster_rows()}
    assert rows["configarr"]["kind"] == "CronJob"
    assert rows["daily-backup"]["kind"] == "Longhorn `backup`"


def test_hosts_that_differ_on_a_timers_schedule_get_a_row_each():
    rows = [r for r in g.build_timer_rows() if r["name"] == "homelab-updater.timer"]
    assert {r["host"] for r in rows} == {
        "daniel-box, daniel-pi5, daniel-server",
        "daniel-pi0",
    }
