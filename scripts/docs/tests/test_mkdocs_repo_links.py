"""The repo-path link hook, and the thing that can break it silently.

`mkdocs build --strict` validates markdown links while rendering; `on_page_content` runs
after that, so nothing upstream checks a single href this hook emits. These tests are the
gate, and they carry the two halves that must agree: the anchors injected into the Scripts
page, and the links pointed at them.
"""

import markdown
import pytest
import yaml

from docs import _mkdocs_repo_links as hook
from lib.repo_paths import REPO

DOCS = REPO / "docs"
SCRIPTS_MD = DOCS / "reference/scripts.md"

# mkdocs excludes these two, so the real index holds no key for them; a link to an unbuilt page
# would 404.
_EXCLUDED = ("superpowers/", "adr/template.md")


def _markdown_extensions() -> list[str]:
    """The extensions mkdocs.yml configures, so a fixture renders the way the site does."""

    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_multi_constructor(
        "tag:yaml.org,2002:python/name:", lambda loader, suffix, node: suffix
    )
    _Loader.add_multi_constructor("!", lambda loader, suffix, node: suffix)
    config = yaml.load((REPO / "mkdocs.yml").read_text(), Loader=_Loader)
    return [
        entry if isinstance(entry, str) else next(iter(entry))
        for entry in config["markdown_extensions"]
    ]


def _render(text: str) -> str:
    return markdown.markdown(text, extensions=_markdown_extensions())


@pytest.fixture(scope="module")
def paths() -> set[str]:
    return hook.script_paths(SCRIPTS_MD.read_text())


@pytest.fixture(scope="module")
def index(paths: set[str]) -> dict[str, tuple[str, str]]:
    doc_uris = {
        path.relative_to(DOCS).as_posix()
        for path in DOCS.rglob("*.md")
        if not path.relative_to(DOCS).as_posix().startswith(_EXCLUDED)
    }
    return hook.build_index(doc_uris, paths, hook.ambiguous_basenames(REPO, paths))


def test_every_script_on_the_page_is_read_off_it(paths: set[str]) -> None:
    assert "scripts/docs/service_catalog.py" in paths
    assert "scripts/diagnostics/probe.py" in paths
    # The Tests column is code spans too; only the first cell of a row is a script.
    assert all(path.startswith("scripts/") for path in paths)


def test_every_documented_script_gets_an_anchor(paths: set[str]) -> None:
    """The regex must match Python-Markdown's real table HTML, not a guess at it.

    A silent miss here drops every anchor and leaves each link pointing at a fragment that
    does not exist -- which still renders as a working link to the top of the page.
    """
    anchored = hook.add_script_anchors(_render(SCRIPTS_MD.read_text()), paths)
    missing = {
        path for path in paths if f'id="{hook.anchor_for(path)}"' not in anchored
    }
    assert not missing
