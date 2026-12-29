"""Markdown extension: link a repo path in the prose to where this site documents it.

A page that says `scripts/docs/service_catalog.py` names a thing this site already has a row
about, and left as a bare code span the reader has to go and find it. This extension turns every
such span into a link to the place the docs site documents that path.

WHAT IT LINKS, AND WHY ONLY THAT. Two families, because those are the two the site documents
one-to-one:

  * a script -- `scripts/docs/build_docs.py`, or the bare `build_docs.py` when no other file
    in the tree carries that name -- links to its own row on the Scripts reference page.
  * a docs page -- `docs/deploy/secret-rotation.md` -- links to that page.

A role path such as `k8s/roles/netpol-baseline/tasks/main.yml` is deliberately NOT
linked. The Services page documents *netpol-baseline*: its node, route, auth and
backup tier. It documents nothing about that file, and `tasks/main.yml` and
`defaults/main.yml` would both land on the same row, telling the reader nothing about either.
A link that answers a question the reader did not ask is worse than the plain code span.

THE BARE FORM IS A FUNCTION OF THE TRACKED TREE. `ambiguous_basenames` reads git's index, not
the disk, so an untracked file, a virtualenv or a second checkout below the repo never withdraws
a script's bare-form link. A file named after a script is counted once it is staged.

WHY AT BUILD TIME AND NOT A SCRIPT IN THE PAGE. `assets/fqdn-links.js` runs in the browser
because the name it resolves depends on whether the reader is on the LAN or the public name,
which nothing static can know. A path -> URL map has no such problem: both halves are known at build time. Resolving here produces real
anchors in the HTML, costs the reader no JavaScript, and lets a test check every emitted href
against the tree.

WHERE THE ANCHORS COME FROM. The Scripts page is a set of tables and a Usage section; only 7
of its 50 scripts have a heading of their own, so a heading id cannot be the target. This module
injects `id="script-<path>"` onto the Script cell of every row as it rewrites that page, and
`assets/extra.css` highlights the targeted row. The generator is not involved -- one file owns
both halves of the mapping, so an anchor cannot be emitted without a link that reaches it, or
the other way round.

THE LINKS ARE WRITTEN AS SOURCE PATHS. Zensical rewrites a relative `.md` link in the rendered HTML
to the page's address, so this module emits `../reference/scripts.md#script-...` and computes no
URL. `--strict` does NOT validate what it emits, because Zensical collects the links it checks from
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
from lib.git import tracked_matching

SCRIPTS_PAGE = "reference/scripts.md"

_TABLE_ROW_PATH = re.compile(r"^\|\s*`([^`]+)`\s*\|")

# Left alone: a fenced block shows a command, an anchor already goes somewhere, and a heading
# carries its own permalink.
_PROTECTED = re.compile(
    r"<pre\b[\s\S]*?</pre>|<a\b[\s\S]*?</a>|<h[1-6]\b[\s\S]*?</h[1-6]>", re.IGNORECASE
)

# Only an attribute-free code span is a candidate, which excludes the Script cells this module just
# gave an id.
_CODE = re.compile(r"<code>([^<]+)</code>")

# The line is not addressable on this site, so it is stripped for the lookup and kept in the link
# text.
_LINE_SUFFIX = re.compile(r":\d+(?:-\d+)?$")

# The Script cell of a rendered table row.
_SCRIPT_CELL = re.compile(r"(<tr[^>]*>\s*<td[^>]*>\s*)<code>([^<]+)</code>")


def script_paths(markdown: str) -> set[str]:
    """The script paths `docs/reference/scripts.md` documents, read off its tables."""
    return {
        match.group(1)
        for match in (_TABLE_ROW_PATH.match(line) for line in markdown.splitlines())
        if match
    }


def anchor_for(path: str) -> str:
    """`scripts/docs/service_catalog.py` -> `script-docs-service_catalog-py`."""
    stem = path.removeprefix("scripts/")
    return "script-" + stem.replace("/", "-").replace(".", "-")


def ambiguous_basenames(repo: Path, paths: set[str]) -> set[str]:
    """Basenames that do not identify one script.

    A bare `probe.py` in the prose is only unambiguous if exactly one file in the tree carries
    that name. Two scripts in different subdirectories are as ambiguous as a script and a role
    file. This is what decides whether the bare form gets a link or only the full path does.
    Only tracked files count, so the checkout at `repo` must be a git checkout.
    """
    ambiguous: set[str] = set()
    seen: set[str] = set()
    for path in paths:
        name = path.rsplit("/", 1)[-1]
        if name in seen:
            ambiguous.add(name)
        seen.add(name)

    ambiguous.update(
        found.name
        for found in tracked_matching(repo, *(f"**/{name}" for name in seen))
        if found.relative_to(repo).as_posix() not in paths
    )
    return ambiguous


def build_index(
    doc_uris: set[str], paths: set[str], ambiguous: set[str]
) -> dict[str, tuple[str, str]]:
    """Path as written in the prose -> (the page's src_uri, the anchor on it)."""
    index: dict[str, tuple[str, str]] = {}
    for uri in doc_uris:
        index[f"docs/{uri}"] = (uri, "")
    for path in paths:
        target = (SCRIPTS_PAGE, anchor_for(path))
        index[path] = target
        name = path.rsplit("/", 1)[-1]
        if name not in ambiguous:
            index[name] = target
    return index


def lookup(index: dict[str, tuple[str, str]], text: str) -> tuple[str, str] | None:
    """Resolve one code span's text, tolerating a `:line` suffix and a trailing slash."""
    key = _LINE_SUFFIX.sub("", text.strip()).rstrip("/")
    return index.get(key)


def add_script_anchors(page_html: str, paths: set[str]) -> str:
    """Give every Script cell on the Scripts page an id, so a link can reach the row."""
    seen: set[str] = set()

    def substitute(match: re.Match[str]) -> str:
        prefix, path = match.group(1), match.group(2)
        if path not in paths or path in seen:
            return match.group(0)
        seen.add(path)
        return f'{prefix}<code id="{anchor_for(path)}">{path}</code>'

    return _SCRIPT_CELL.sub(substitute, page_html)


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
def _site_index(
    docs: Path, exclude_docs: str
) -> tuple[set[str], dict[str, tuple[str, str]]]:
    """The documented script paths, and the path index over every page the site builds.

    An excluded page is left out, because a link to it would reach nothing.
    """
    excluded = GitIgnoreSpec.from_lines(exclude_docs.splitlines())
    doc_uris = {
        uri
        for page in docs.rglob("*.md")
        if not excluded.match_file(uri := page.relative_to(docs).as_posix())
    }
    paths = script_paths((docs / SCRIPTS_PAGE).read_text(encoding="utf-8"))
    return paths, build_index(doc_uris, paths, ambiguous_basenames(docs.parent, paths))


class RepoLinks(Postprocessor):
    """Rewrite the bare repo-path mentions of one rendered page into links."""

    def run(self, text: str) -> str:
        page = current_page(self.md)
        paths, index = _site_index(page.docs, page.exclude_docs)

        if page.uri == SCRIPTS_PAGE:
            text = add_script_anchors(text, paths)

        def resolve(span: str) -> str | None:
            """The link for one code span, relative to the page's own source file."""
            found = lookup(index, span)
            if found is None:
                return None
            uri, anchor = found
            # A page naming itself with nothing to jump to would link the reader nowhere.
            if uri == page.uri:
                return f"#{anchor}" if anchor else None
            relative = posixpath.relpath(uri, posixpath.dirname(page.uri) or ".")
            return f"{relative}#{anchor}" if anchor else relative

        return link_paths(text, resolve)


class RepoLinksExtension(Extension):
    def extendMarkdown(self, md: Markdown) -> None:
        # After every other postprocessor, so code spans and raw HTML are already in place.
        md.postprocessors.register(RepoLinks(md), "repo_links", -100)
