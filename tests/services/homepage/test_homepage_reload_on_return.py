"""homepage's custom.js reloads a tab the operator returns to once its last load is stale.

The calendar widget keeps every event it ever fetched until the page reloads, so a stale tab
shows a checked-off or rescheduled task on two days. These run the rendered script under node
with a fake document, window and clock, and record whether it asked for a reload.

Skipped where node is absent, like scripts/tests/test_table_filter_js.py.

Run: uv run pytest tests/services/homepage/test_homepage_reload_on_return.py
"""

import json
import shutil
import subprocess

import pytest

from _homepage_config import config_files

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)

_HARNESS = """
const fs = require("fs");
const m = { exports: {} };
new Function("module", fs.readFileSync(0, "utf8"))(m);
const handlers = [];
let clock = 0, reloads = 0;
const doc = { visibilityState: "visible", addEventListener: (_, f) => handlers.push(f) };
const win = { location: { reload: () => reloads++ }, addEventListener: (_, f) => handlers.push(f) };
m.exports.reloadOnReturn(doc, win, () => clock);
clock = Number(process.argv[1]) * 1000;
doc.visibilityState = process.argv[2];
handlers.forEach((f) => f());
console.log(JSON.stringify(reloads));
"""


def _reloads(seconds_away: int, visibility: str = "visible") -> int:
    """How many reloads the script asks for when the tab fires its return events."""
    result = subprocess.run(
        ["node", "-e", _HARNESS, "--", str(seconds_away), visibility],
        input=config_files()["custom.js"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        pytest.fail(f"node failed: {result.stderr.strip()[:800]}")
    return json.loads(result.stdout)


def test_returning_after_a_calendar_refetch_reloads_the_page():
    assert _reloads(5 * 60) >= 1


def test_returning_within_a_refetch_keeps_the_page():
    assert _reloads(5 * 60 - 1) == 0


def test_a_tab_still_hidden_never_reloads():
    assert _reloads(60 * 60, "hidden") == 0


def test_the_script_holds_nothing_flux_would_substitute():
    assert "${" not in config_files()["custom.js"]
