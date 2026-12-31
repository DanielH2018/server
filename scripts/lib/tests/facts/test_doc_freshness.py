"""doc_freshness: the moved rule, and the survey over the live pages."""

from lib import doc_freshness as f
from lib.git_testing import commit, init_repo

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


def test_the_survey_dates_hand_written_pages_and_their_sources(tmp_path):
    repo = init_repo(tmp_path / "repo")
    skipped = (
        "docs/reference/services.md",
        "docs/archive/old.md",
        "docs/internal/x.md",
    )
    commit(
        repo,
        "pages",
        **{
            "docs/index.md": "Nothing named.",
            "docs/deploy/deploying.md": "`scripts/deploy.sh` runs.",
            "scripts/deploy.sh": "",
            "scripts/unnamed.sh": "",
        },
        **dict.fromkeys(skipped, "`scripts/deploy.sh`"),
    )
    pages = {page.page: page for page in f.survey(repo)}
    # The table links each page, and a link to a page the site does not build fails the build.
    assert pages.keys() == {"docs/index.md", "docs/deploy/deploying.md"}
    page = pages["docs/deploy/deploying.md"]
    assert page.sources == [("scripts/deploy.sh", page.changed)]
