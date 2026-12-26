"""No page of the docs site shows a reader a code that only its authors can look up.

`PAGES_WITH_CODES` lists the pages written before this check that still do. A page leaves the
list in the PR that cleans it, and no page joins it.
"""

import pytest

from docs.reader_text import codes_in, plain
from lib.git import git_stdout
from lib.repo_paths import REPO

PAGES_WITH_CODES = frozenset(
    (REPO / "scripts/docs/tests/pages_with_codes.txt").read_text().split()
)


def _hand_written_pages() -> list[str]:
    """Every served page but the archive, which is history, and the generated tables.

    A generated table copies text from the whole tree, so a code in one new comment would fail the
    docs-refresh run that commits it. `plain` cleans those, and the tests below cover it.
    """
    listed = git_stdout("ls-files", "--", "docs/**.md", cwd=REPO).splitlines()
    skipped = ("docs/archive/", "docs/reference/", "docs/adr/template.md")
    return [page for page in listed if not page.startswith(skipped)]


def test_no_page_shows_a_reader_a_code():
    pages = _hand_written_pages()
    assert {
        "docs/index.md",
        "docs/adr/index.md",
        "docs/recovery/break-glass.md",
    } <= set(pages)
    found = {
        page: codes for page in pages if (codes := codes_in((REPO / page).read_text()))
    }
    broken = {
        page: codes for page, codes in found.items() if page not in PAGES_WITH_CODES
    }
    assert not broken, (
        "Say what each code stands for, or link the page that explains it by its title. "
        f"page: [(line, code)]: {broken}"
    )
    assert not PAGES_WITH_CODES - set(found), (
        "clean pages to drop from pages_with_codes.txt: "
        f"{sorted(PAGES_WITH_CODES - set(found))}"
    )


@pytest.mark.parametrize(
    "text",
    [
        "The operator ruled it in ADR-0029.",
        "H7.53 deleted the deployer.",
        "D5 is done.",
        "Slice 4.5 fenced the last pods.",
        "Phase C is not planned.",
    ],
)
def test_a_code_in_a_sentence_is_flagged(text):
    assert codes_in(text)


@pytest.mark.parametrize(
    "text",
    [
        "R2 holds the daily backups and B2 the weekly ones.",
        "[Flux Deploys the Cluster](0020-flux.md) replaced it.",
        "The status line reads `Superseded by ADR-0020`.",
        "---\nstatus: Superseded by ADR-0020\n---\n\nA page.",
        "```\nH7.53\n```\nA page drawn with D2.",
    ],
)
def test_plain_text_code_and_link_targets_are_clean(text):
    assert codes_in(text) == []


def test_generated_text_loses_its_codes(tmp_path):
    records = tmp_path / "docs" / "adr"
    records.mkdir(parents=True)
    (records / "0033-games.md").write_text("---\n---\n\n# Starting Games\n")
    assert (
        plain(
            "no scale verb (ADR-0033) for a prune (D4.4, H6.12), set (2026-10-23, D5 step 31).",
            tmp_path,
        )
        == "no scale verb ([Starting Games](../adr/0033-games.md)) for a prune, set (2026-10-23)."
    )
    assert plain("see ADR-0099", tmp_path) == "see ADR-0099"
