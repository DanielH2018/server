"""The repo's two Markdown extensions, checked on a real build of the site.

`zensical build --strict` checks the links in the Markdown source, so it passes a broken link that
`_repo_links` adds. It also passes when an upgrade stops running an extension.
"""

import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import pytest

from docs import _repo_links
from lib.doc_freshness import hand_written_pages
from lib.facts.citations import tracked_files
from lib.git_testing import commit, init_repo
from lib.repo_paths import REPO

ORIGIN = "https://docs.invalid/"
REPO_LINK = re.compile(r'<a class="repo-path" href="([^"]+)"')


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """Site-relative URL path -> HTML, from a build of this checkout's pages.

    Zensical refuses a docs directory outside the folder that holds its config, and both extensions
    read git. The build therefore runs in a copy that is a repo of its own, which also leaves the
    checkout's `site/` alone.
    """
    root = init_repo(tmp_path_factory.mktemp("docs-site") / "repo")
    shutil.copytree(REPO / "docs", root / "docs")
    shutil.copy(REPO / "mkdocs.yml", root)
    commit(root, "docs")
    built = subprocess.run(
        ["uv", "run", "--project", str(REPO), "--frozen", "--no-sync"]
        + ["zensical", "build", "--clean", "--strict"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert built.returncode == 0, built.stderr
    pages = (root / "site").rglob("*.html")
    return {_url(page.relative_to(root / "site")): page.read_text() for page in pages}


def _url(page: Path) -> str:
    return page.as_posix().removesuffix("index.html")


def test_every_documented_script_gets_an_anchor(site: dict[str, str]) -> None:
    """A missing anchor leaves each link to it opening the top of the page."""
    paths = _repo_links.script_paths((REPO / "docs/reference/scripts.md").read_text())
    assert "scripts/docs/service_catalog.py" in paths
    page = site["reference/scripts/"]
    assert not {p for p in paths if f'id="{_repo_links.anchor_for(p)}"' not in page}


def test_every_repo_path_link_reaches_a_page_and_its_anchor(
    site: dict[str, str],
) -> None:
    links = {
        urljoin(ORIGIN + url, href)
        for url, page in site.items()
        for href in REPO_LINK.findall(page)
    }
    assert f"{ORIGIN}reference/scripts/#script-docs-build_docs-py" in links
    dead = []
    for link in links:
        target = urlsplit(link)
        page = site.get(target.path.removeprefix("/"))
        if page is None or (target.fragment and f'id="{target.fragment}"' not in page):
            dead.append(link)
    assert not dead


def test_every_hand_written_page_carries_its_freshness_footer(
    site: dict[str, str],
) -> None:
    stamped = sum('class="doc-freshness"' in page for page in site.values())
    excluded = ("docs/internal/", "docs/adr/template.md")
    written = [
        page
        for page in hand_written_pages(REPO, tracked_files(REPO))
        if not page.startswith(excluded)
    ]
    assert "docs/index.md" in written
    assert stamped == len(written)
