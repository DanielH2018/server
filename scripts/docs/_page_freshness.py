"""Markdown extension: stamp every hand-written page with its age and its moved sources.

The generated reference pages already say when they were built. This gives the other
pages the equivalent, computed at build time from git so nothing is committed: the date of
the page's last change, how many repo files it names, and which of those changed after it.
`scripts/lib/doc_freshness.py` carries the definitions; `reference/freshness.py` renders
the same numbers as one table across all pages, so a reader can go from "this page looks
old" to "these are the pages to reread".

Built at build time rather than committed for the same reason `build-info.json` is: a
stamp that changes whenever any source changes would be a commit on nearly every cron run.

The footer is appended as Markdown so the theme styles it like the rest of the page;
`assets/extra.css` mutes `.doc-freshness`.
"""

import functools
import posixpath

from markdown import Extension, Markdown
from markdown.preprocessors import Preprocessor

from docs._site_page import current_page
from lib.doc_freshness import (
    PageFreshness,
    is_hand_written,
    last_change_dates,
    page_freshness,
)
from lib.facts.citations import tracked_files

TABLE = "reference/freshness.md"  # src_uri of the page reference/freshness.py writes


def footer(fresh: PageFreshness, table_link: str) -> str:
    """The stamp for one page, as Markdown appended below a rule.

    Args:
        fresh: the page's PageFreshness.
        table_link: the freshness table's URL relative to this page.
    """
    changed = fresh.changed or "not committed"
    parts = [f"Last content change: {changed}."]
    if fresh.sources:
        parts.append(f"Repo files this page names: {len(fresh.sources)}")
        if fresh.moved:
            listed = ", ".join(f"`{p}` ({d})" for p, d in fresh.moved)
            parts[-1] += f", of which {len(fresh.moved)} changed since: {listed}."
        else:
            parts[-1] += ", none changed since."
    parts.append(f"The [freshness table]({table_link}) ranks every page.")
    return '\n\n---\n\n<p class="doc-freshness" markdown>' + " ".join(parts) + "</p>\n"


tracked_in = functools.cache(tracked_files)
dates_in = functools.cache(last_change_dates)


class Freshness(Preprocessor):
    """Append the stamp to one hand-written page's Markdown, before anything parses it."""

    def run(self, lines: list[str]) -> list[str]:
        site_page = current_page(self.md)
        page = f"docs/{site_page.uri}"
        # The file and not `lines`: Zensical strips the frontmatter that marks a generated page.
        source = (site_page.docs / site_page.uri).read_text(encoding="utf-8")
        if not is_hand_written(page, source):
            return lines
        repo = site_page.docs.parent
        fresh = page_freshness(page, source, dates_in(repo), tracked_in(repo))
        link = posixpath.relpath(TABLE, posixpath.dirname(site_page.uri) or ".")
        body = "\n".join(lines).rstrip("\n")
        return (body + footer(fresh, link)).split("\n")


class FreshnessExtension(Extension):
    def extendMarkdown(self, md: Markdown) -> None:
        # Ahead of md_in_html, which parses the footer's `markdown` attribute.
        md.preprocessors.register(Freshness(md), "page_freshness", 100)
