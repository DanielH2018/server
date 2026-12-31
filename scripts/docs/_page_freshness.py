"""Markdown extension: stamp every hand-written page with the date of its last change.

The generated reference pages already say when they were built. This gives the other pages the
equivalent, read from git at build time so nothing is committed.

The footer is appended as Markdown so the theme styles it like the rest of the page;
`assets/extra.css` mutes `.doc-freshness`.
"""

import functools
import re
from pathlib import Path

from markdown import Extension, Markdown
from markdown.preprocessors import Preprocessor

from docs._site_page import current_page
from lib.git import git_stdout


@functools.cache
def last_change_dates(repo: Path) -> dict[str, str]:
    """The last-change date of every path in history.

    One log over the whole history: a `git log -1` per page would start a process for each.
    """
    log = git_stdout("log", "--format=%cs", "--name-only", cwd=repo)
    dates: dict[str, str] = {}
    current = ""
    for line in log.splitlines():
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", line):
            current = line
        elif line:
            dates.setdefault(line, current)
    return dates


def is_hand_written(uri: str, text: str) -> bool:
    """Whether the page at `uri` under docs/ is a live page that a person wrote."""
    if uri.startswith("archive/"):
        return False
    # Only a frontmatter marker counts: a page about the generators names the key in prose.
    return not re.match(r"---\n(?:.+\n)*?generated_from:", text)


class Freshness(Preprocessor):
    """Append the stamp to one hand-written page's Markdown, before anything parses it."""

    def run(self, lines: list[str]) -> list[str]:
        site_page = current_page(self.md)
        # The file and not `lines`: Zensical strips the frontmatter that marks a generated page.
        source = (site_page.docs / site_page.uri).read_text(encoding="utf-8")
        if not is_hand_written(site_page.uri, source):
            return lines
        dates = last_change_dates(site_page.docs.parent)
        changed = dates.get(f"docs/{site_page.uri}", "not committed")
        stamp = f'<p class="doc-freshness">Last content change: {changed}.</p>'
        return ["\n".join(lines).rstrip("\n"), "", "---", "", stamp, ""]


class FreshnessExtension(Extension):
    def extendMarkdown(self, md: Markdown) -> None:
        # Ahead of the step that takes raw HTML out of the text.
        md.preprocessors.register(Freshness(md), "page_freshness", 100)
