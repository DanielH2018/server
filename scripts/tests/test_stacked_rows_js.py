"""Tests for docs/assets/stacked-rows.js — the marks a phone draws a wide table's rows from.

HOW. The script exports its pure half under node: which tables are wide, and what each cell
carries. These call that half directly. The drawing, in docs/assets/extra.css, was driven in a
headless Chromium against a local build when it landed, as test_table_filter_js.py says of its
own DOM half.

Skipped where node is absent, like test_table_filter_js.py.

Run: uv run pytest scripts/tests/test_stacked_rows_js.py
"""

import json
import re
import shutil
import subprocess

import pytest

from lib.repo_paths import REPO

ASSETS = REPO / "docs" / "assets"
SCRIPT = ASSETS / "stacked-rows.js"

needs_node = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)


def _call(function: str, *args):
    """What the script's exported `function` returns for `args`, round-tripped as JSON."""
    call = f"require({json.dumps(str(SCRIPT))}).{function}(...{json.dumps(args)})"
    result = subprocess.run(
        ["node", "-e", f"console.log(JSON.stringify({call}))"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(result.stdout)


@needs_node
def test_each_cell_after_the_first_carries_its_columns_name():
    marks = _call("cellMarks", ["Service", "Node", "Auth"], ["example", "box", "none"])
    assert [mark["label"] for mark in marks] == ["", "Node", "Auth"]


@needs_node
def test_a_cell_with_nothing_to_read_is_marked_empty():
    marks = _call("cellMarks", ["Script", "Tests", "Exit"], ["a.py", "—", ""])
    assert [mark["empty"] for mark in marks] == [False, True, True]


@needs_node
def test_a_table_of_three_columns_stays_a_table():
    assert not _call("isWide", ["Fact", "Value", "Why"])
    assert _call("isWide", ["Service", "Node", "Route", "Auth"])


def test_the_page_loads_the_marks_the_stylesheet_reads():
    css = (ASSETS / "extra.css").read_text()
    read = set(re.findall(r"\[(data-(?:stacked|label|empty))\]", css))
    assert read == {"data-stacked", "data-label", "data-empty"}
    assert all(f'"{mark}"' in SCRIPT.read_text() for mark in read)
    assert "  - assets/stacked-rows.js\n" in (REPO / "mkdocs.yml").read_text()
