"""doc_freshness: the moved rule, and the survey over the live pages."""

from lib import doc_freshness as f
from lib.repo_paths import REPO

TRACKED = {
    "docs/deploy/deploying.md",
    "scripts/deploy.sh",
    "hosts/components/k3s-server/defaults/main.yml",
}


def test_a_source_changed_after_the_page_is_moved():
    dates = {
        "docs/deploy/deploying.md": "2026-08-01",
        "scripts/deploy.sh": "2026-09-01",
        "hosts/components/k3s-server/defaults/main.yml": "2026-07-01",
    }
    text = "`scripts/deploy.sh` reads `k3s-server/defaults/main.yml`"
    got = f.page_freshness("docs/deploy/deploying.md", text, dates, TRACKED)
    assert got.changed == "2026-08-01"
    assert [p for p, _ in got.sources] == [
        "scripts/deploy.sh",
        "hosts/components/k3s-server/defaults/main.yml",
    ]
    assert got.moved == [("scripts/deploy.sh", "2026-09-01")]


def test_the_survey_finds_the_live_pages():
    pages = f.survey(REPO)
    names = {p.page for p in pages}
    assert "docs/deploy/deploying.md" in names
    assert "docs/index.md" in names
    assert not any(n.startswith("docs/reference/") for n in names)
    assert not any(n.startswith("docs/archive/") for n in names)
    # The table links each page, and a link to a page the site does not build fails the build.
    assert not any(n.startswith("docs/internal/") for n in names)
    assert len(pages) >= 30
    # Nearly every page names something; a walk that found no sources anywhere is broken.
    assert sum(len(p.sources) for p in pages) >= 100
