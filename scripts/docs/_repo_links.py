"""Markdown extension: link a docs page's path in the prose to that page.

A page that says `docs/deploy/secret-rotation.md` names a page this site has, and a bare code
span leaves the reader to go and find it. This extension turns each such span into a link.

A path to code, such as `k8s/roles/netpol-baseline/tasks/main.yml`, stays a plain code span,
because the site has no page about that one file.

WHY AT BUILD TIME AND NOT A SCRIPT IN THE PAGE. `assets/fqdn-links.js` runs in the browser
because the name it resolves depends on whether the reader is on the LAN or the public name,
which nothing static can know. Both halves of a path -> page map are known at build time, so the
links are real anchors in the HTML and a test checks each one.

THE LINKS ARE WRITTEN AS SOURCE PATHS. Zensical rewrites a relative `.md` link in the rendered HTML
to the page's address, so this module emits `../deploy/secret-rotation.md` and computes no URL.
`--strict` does NOT validate what it emits, because Zensical collects the links it checks from
the Markdown source. `test_site_extensions.py` checks every emitted link on a real build.
"""

import functools
import html
import posixpath
import re
from collections.abc import Callable
from pathlib import Path

from markdown import Extension, Markdown
from markdown.postprocessors import Postprocessor
from pathspec import GitIgnoreSpec

from docs._site_page import current_page


# Left alone: a fenced block shows a command, an anchor already goes somewhere, and a heading
# carries its own permalink.
_PROTECTED = re.compile(
    r"<pre\b[\s\S]*?</pre>|<a\b[\s\S]*?</a>|<h[1-6]\b[\s\S]*?</h[1-6]>", re.IGNORECASE
)

_CODE = re.compile(r"<code>([^<]+)</code>")

# The line is not addressable on this site, so it is stripped for the lookup and kept in the link
# text.
_LINE_SUFFIX = re.compile(r":\d+(?:-\d+)?$")


def link_paths(page_html: str, resolve: Callable[[str], str | None]) -> str:
    """Wrap every resolvable code span outside a protected region in a link.

    `resolve` takes the span's text and returns an href, or None to leave it alone.
    """

    def substitute(match: re.Match[str]) -> str:
        href = resolve(html.unescape(match.group(1)))
        if href is None:
            return match.group(0)
        escaped = html.escape(href, quote=True)
        return f'<a class="repo-path" href="{escaped}">{match.group(0)}</a>'

    pieces: list[str] = []
    position = 0
    for protected in _PROTECTED.finditer(page_html):
        pieces.append(_CODE.sub(substitute, page_html[position : protected.start()]))
        pieces.append(protected.group(0))
        position = protected.end()
    pieces.append(_CODE.sub(substitute, page_html[position:]))
    return "".join(pieces)


@functools.cache
def _site_pages(docs: Path, exclude_docs: str) -> frozenset[str]:
    """The path under `docs` of every page the site builds.

    An excluded page is left out, because a link to it would reach nothing.
    """
    excluded = GitIgnoreSpec.from_lines(exclude_docs.splitlines())
    return frozenset(
        uri
        for page in docs.rglob("*.md")
        if not excluded.match_file(uri := page.relative_to(docs).as_posix())
    )


class RepoLinks(Postprocessor):
    """Rewrite the bare repo-path mentions of one rendered page into links."""

    def run(self, text: str) -> str:
        page = current_page(self.md)
        pages = _site_pages(page.docs, page.exclude_docs)

        def resolve(span: str) -> str | None:
            """The link for one code span, relative to the page's own source file."""
            path = _LINE_SUFFIX.sub("", span.strip())
            uri = path.removeprefix("docs/")
            # A page naming itself has nothing to jump to.
            if uri == path or uri not in pages or uri == page.uri:
                return None
            return posixpath.relpath(uri, posixpath.dirname(page.uri) or ".")

        return link_paths(text, resolve)


class RepoLinksExtension(Extension):
    def extendMarkdown(self, md: Markdown) -> None:
        # After every other postprocessor, so code spans and raw HTML are already in place.
        md.postprocessors.register(RepoLinks(md), "repo_links", -100)
