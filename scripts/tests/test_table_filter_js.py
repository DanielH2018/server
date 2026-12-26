"""Tests for docs/assets/table-filter.js — the filter bar on the long docs tables.

HOW. The script exports its pure half under node: which tables get a bar, which columns get
a dropdown, whether a row matches, and how a filter is written to and read from the query
string. These call that half directly. The DOM half -- building the bar, hiding rows and
sections, clearing the filter for a link into a hidden row -- was driven in a headless
Chromium against a local build when it landed; the repo has no DOM harness, and a stub of
tables, headings and events would test the stub.

Skipped where node is absent, like test_fqdn_links_js.py.

Run: uv run pytest scripts/tests/test_table_filter_js.py
"""

import json
import shutil
import subprocess

import pytest

from lib.repo_paths import REPO

SCRIPT = REPO / "docs" / "assets" / "table-filter.js"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)

_HARNESS = """
const api = require(SCRIPT_PATH);
const result = api[process.argv[1]](...JSON.parse(process.argv[2]));
console.log(JSON.stringify(result === undefined ? null : result));
"""


def _call(function: str, *args):
    """What the script's exported `function` returns for `args`, round-tripped as JSON."""
    harness = _HARNESS.replace("SCRIPT_PATH", json.dumps(str(SCRIPT)))
    result = subprocess.run(
        ["node", "-e", harness, "--", function, json.dumps(args)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        pytest.fail(f"node failed: {result.stderr.strip()[:800]}")
    return json.loads(result.stdout.strip())
