"""Tests for the page scripts/docs/reference/scripts.py renders: render_markdown's output.

test_gen_reference_scripts.py holds the row-building and classification tests.
Fixture-driven: a synthetic scripts/ directory under tmp_path, except the `live_page` tests,
which render the real tree.

Run: uv run pytest scripts/docs/tests/test_gen_reference_scripts_markdown.py
"""

import textwrap

import pytest

from docs.reference import scripts as g


def _write(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body))


@pytest.fixture(scope="module")
def live_page(live_verdicts):
    """The page as the docs-refresh cron would write it from the tree at HEAD."""
    return g.render_markdown(g.build_rows(verdicts=live_verdicts))


def _rows(scripts):
    """`build_rows` over a synthetic tree, classified against that tree alone."""
    return g.build_rows(scripts, repo=scripts)


def test_markdown_opens_with_the_provenance_banner(tmp_path):
    _write(tmp_path / "probe.py", '"""Summary."""\n')
    out = g.render_markdown(_rows(tmp_path))
    assert out.startswith("---\n")
    assert "generated_from: scripts/docs/reference/scripts.py" in out


def test_markdown_ends_with_exactly_one_newline(tmp_path):
    """A second newline makes end-of-file-fixer rewrite the page and abort the cron."""
    _write(tmp_path / "probe.py", '"""Summary."""\n')
    out = g.render_markdown(_rows(tmp_path))
    assert out.endswith("\n")
    assert not out.endswith("\n\n")
