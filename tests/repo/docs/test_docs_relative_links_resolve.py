"""Guard: every link to a heading on the docs site names a heading its target page has.

`mkdocs --strict`, which the docs hook runs, refuses a link to a page that is gone. It passes a
link to a heading that is gone, and the reader then lands at the top of the page.

Run: uv run pytest tests/repo/docs/test_docs_relative_links_resolve.py
"""

import re
from pathlib import Path

from _doc_anchors import anchors
from _helpers import REPO
from lib.proc_testing import run


_ANCHOR_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s#:]*)#([^)\s]+)\)")


def broken_anchors(page: Path) -> list[str]:
    """Links in `page` to a heading that its target page does not have."""
    return [
        f"{path}#{anchor}"
        for path, anchor in _ANCHOR_LINK.findall(page.read_text())
        if (target := page.parent / path if path else page).suffix == ".md"
        and target.is_file()
        and anchor not in anchors(target)
    ]


def site_pages() -> list[Path]:
    """Every markdown page mkdocs builds, archive included.

    Deliberately NOT `_helpers.discover_docs()`, which excludes `docs/archive/`. mkdocs builds and serves the
    archive (`not_in_nav` keeps it out of the nav, not out of the site), so a link that 404s
    there 404s for a reader who followed one into it.

    `git ls-files` rather than rglob, for the reason `discover_docs` records: this repo grows a
    full working tree per live session under `.claude/worktrees/<name>/`, and an rglob would
    judge this commit against other sessions' checkouts.
    """
    listed = run(
        ["git", "ls-files", "-z", "--", "docs/**.md"], cwd=REPO, check=True
    ).stdout
    return sorted(REPO / rel for rel in listed.split("\0") if rel)


def test_every_link_to_a_heading_on_the_docs_site_resolves():
    """The Scripts page is exempt: a build hook writes its anchors, so its Markdown has none."""
    pages = [p for p in site_pages() if p != REPO / "docs/reference/scripts.md"]
    broken = {str(doc): links for doc in pages if (links := broken_anchors(doc))}
    assert not broken, f"links to a heading the page does not have: {broken}"


def test_a_link_to_a_heading_is_clean_until_the_heading_moves(tmp_path):
    page = tmp_path / "here.md"
    page.write_text("[x](there.md#a-421-outlives-it) and [y](#own)\n\n## Own\n")
    there = tmp_path / "there.md"
    there.write_text("## A `421` outlives it\n")
    assert broken_anchors(page) == []
    there.write_text("## Renamed\n")
    assert broken_anchors(page) == ["there.md#a-421-outlives-it"]
