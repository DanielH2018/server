"""Guard: every relative markdown link on the docs site resolves to a real file.

Moving a document is what breaks these, and nothing else here catches it.
`test_adr_links.py` checks the ADR cross-reference graph, `test_documented_paths_exist.py`
checks repo paths named in prose, and `scripts/tests/test_mkdocs_config.py` checks the nav — an
inline `[text](../thing.md)` inside a page falls through all three. A dead one renders as a
link that 404s on the built site, with nothing red anywhere.

Regrouping `docs/archive/` into subdirectories is the case: every relative link inside the
moved files must deepen by one level, and a sweep that does it can also deepen a link in a
directory that did not move. Every other gate stays green.

A **bare** same-directory link — `[text](sibling.md)`, no `./` — is the same defect and the
easier one to miss, because a pattern matching only paths starting with `.` passes it.
So the pattern below accepts any target that is not a URL, a fragment or an absolute path.

Clean/flagged pairs below, per the repo rule that a new check ships with a proof it can go RED.

Run: uv run pytest tests/repo/docs/test_docs_relative_links_resolve.py
"""

import re
from pathlib import Path

from _doc_anchors import anchors
from _helpers import REPO
from lib.proc_testing import run


_LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]*?)(?:#[^)]*)?\)")

_ANCHOR_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s#:]*)#([^)\s]+)\)")

# An absolute path is resolved by mkdocs against the docs root, not the filesystem.
_NOT_A_RELATIVE_PATH = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|/|<|\{|$)", re.IGNORECASE)


def broken_links(text: str, base: Path) -> list[str]:
    """Relative targets in `text` that do not exist, resolved against directory `base`."""
    return [
        target
        for m in _LINK.finditer(text)
        if not _NOT_A_RELATIVE_PATH.match(target := m.group(1))
        and not (base / target).exists()
    ]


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


def test_every_relative_link_on_the_docs_site_resolves():
    pages = site_pages()
    assert pages, "no docs pages found — the discovery is broken, not the links"
    broken = {
        str(doc): links
        for doc in pages
        if (links := broken_links(doc.read_text(), doc.parent))
    }
    assert not broken, f"relative links pointing at nothing: {broken}"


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


def test_a_link_to_a_real_sibling_is_clean(tmp_path):
    (tmp_path / "sibling.md").write_text("")
    assert broken_links("see [it](./sibling.md)", tmp_path) == []


def test_a_link_to_a_missing_file_is_flagged(tmp_path):
    assert broken_links("see [it](./gone.md)", tmp_path) == ["./gone.md"]


def test_a_link_one_level_too_deep_is_flagged(tmp_path):
    """The exact shape a directory regroup introduces: a correct link deepened once too often."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "here.md").write_text("")
    (tmp_path / "docs" / "sub").mkdir()
    base = tmp_path / "docs" / "sub"
    assert broken_links("[x](../here.md)", base) == []
    assert broken_links("[x](../../here.md)", base) == ["../../here.md"]


def test_an_absolute_url_is_not_treated_as_a_path(tmp_path):
    assert broken_links("[x](https://example.com/a.md)", tmp_path) == []


def test_an_anchor_on_a_real_file_is_clean(tmp_path):
    (tmp_path / "sibling.md").write_text("")
    assert broken_links("[x](./sibling.md#a-heading)", tmp_path) == []


def test_a_bare_sibling_link_is_checked_in_both_directions(tmp_path):
    """No `./` prefix. A pattern matching only `.`-prefixed targets misses these."""
    (tmp_path / "there.md").write_text("")
    assert broken_links("[x](there.md)", tmp_path) == []
    assert broken_links("[x](gone.md)", tmp_path) == ["gone.md"]


def test_an_image_target_is_checked_too(tmp_path):
    assert broken_links("![map](assets/map.svg)", tmp_path) == ["assets/map.svg"]


def test_a_bare_fragment_is_not_a_path(tmp_path):
    assert broken_links("[x](#a-heading)", tmp_path) == []


def test_a_mail_link_is_not_a_path(tmp_path):
    assert broken_links("[x](mailto:someone@example.com)", tmp_path) == []
