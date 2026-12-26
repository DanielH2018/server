"""The repo-path link hook anchors every script row, which `mkdocs build --strict` never checks."""

import markdown
import pytest
import yaml

from docs import _mkdocs_repo_links as hook
from lib.repo_paths import REPO

SCRIPTS_MD = REPO / "docs/reference/scripts.md"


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
