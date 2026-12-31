"""Tests for docs/assets/stacked-rows.js, which picks the tables a phone draws as blocks.

The real script runs under node against a stubbed table. `zensical build --strict` runs no script.
"""

import json
import shutil
import subprocess

import pytest

from lib.repo_paths import REPO

SCRIPT = REPO / "docs" / "assets" / "stacked-rows.js"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)

# A page with one table: a header row, and one body row of the same cells.
_HARNESS = """
const [headers, code] = [JSON.parse(process.argv[1]), process.argv[2]];
const marks = {};
const row = { cells: headers.map((textContent) => ({
  textContent, setAttribute: () => {}, toggleAttribute: () => {},
})) };
const table = {
  tHead: { rows: [row] },
  tBodies: [{ rows: [row] }],
  querySelectorAll: () => [{ textContent: code }],
  setAttribute: (name) => { marks[name] = true; },
};
globalThis.document = { readyState: "complete", querySelectorAll: () => [table] };
require(SCRIPT_PATH);
console.log(JSON.stringify("data-stacked" in marks));
"""


@pytest.mark.parametrize(
    ("headers", "code", "stacked"),
    [
        (["Service", "Node", "Route", "Backup"], "x", True),
        (["Script", "What it does", "Reached by"], "scripts/docs/build_docs.py", True),
        (["Tier", "Cadence", "Secrets"], "assisted", False),
        (["Script", "What it does"], "scripts/docs/build_docs.py", False),
    ],
)
def test_a_table_too_wide_for_a_phone_is_marked(headers, code, stacked):
    harness = _HARNESS.replace("SCRIPT_PATH", json.dumps(str(SCRIPT)))
    result = subprocess.run(
        ["node", "-e", harness, "--", json.dumps(headers), code],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) is stacked
