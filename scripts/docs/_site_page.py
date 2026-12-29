"""Which page of the docs site a Markdown extension is rendering.

Zensical has no documented way for an extension to learn this, so this module is the only one that
imports `zensical.extensions.context`. The exact pin in pyproject.toml holds that import in place.
"""

from dataclasses import dataclass
from pathlib import Path

from markdown import Markdown
from zensical.extensions.context import ContextPreprocessor


@dataclass(frozen=True)
class SitePage:
    """The page being rendered, and where its site lives.

    Attributes:
        docs: the absolute path of the docs directory.
        uri: the page's path under `docs`, e.g. `reference/scripts.md`.
        exclude_docs: the config's `exclude_docs` patterns, one per line.
    """

    docs: Path
    uri: str
    exclude_docs: str


def current_page(md: Markdown) -> SitePage:
    """The page `md` is rendering.

    Raises:
        RuntimeError: Zensical registered no page context, so the build must stop: a page rendered
            without it would lose its links and its footer unnoticed.
    """
    context = ContextPreprocessor.from_markdown(md)
    if context is None:
        raise RuntimeError("zensical registered no rendering context for this page")
    return SitePage(
        docs=Path(context.config["docs_dir"]).resolve(),
        uri=context.page.path,
        exclude_docs=context.config.get("exclude_docs") or "",
    )
