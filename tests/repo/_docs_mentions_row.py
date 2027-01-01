"""The census row holding every `docs/...md` path the tree names to a tracked page."""

from functools import cache

from _row_table import Census, Subject, tracked
from lib.facts.citations import docs_path_mentions
from lib.repo_paths import CRON_STAGED

# The pages here record the tree as it stood.
_HISTORY = "docs/archive/"

_BINARY = (".png", ".jpg", ".svg", ".ico", ".woff", ".woff2", ".gz", ".age")


@cache
def _tracked_paths() -> frozenset[str]:
    return frozenset(tracked())


def _resolves(mention: str) -> bool:
    """A root page, or a page under a role's own `docs/` that the mention is a suffix of."""
    paths = _tracked_paths()
    return mention in paths or any(p.endswith("/" + mention) for p in paths)


def live_text_files() -> list[str]:
    """Every tracked text file that speaks for the tree as it is.

    The pages docs-refresh commits wait for its next run, so they can lag a moved page.
    """
    return [
        rel
        for rel in tracked()
        if not rel.startswith((_HISTORY, *CRON_STAGED)) and not rel.endswith(_BINARY)
    ]


def _corpus() -> list[str]:
    return [rel for rel in live_text_files() if "tests" not in rel.split("/")]


def _dead(subject: Subject) -> list[str]:
    return [m for m in docs_path_mentions(subject.text) if not _resolves(m)]


DOCS_MENTIONS_RESOLVE = Census(
    name="docs-path-mentions-resolve",
    reason=(
        "Moving a docs page breaks every `docs/<page>.md` that names it, in a CLAUDE.md, a "
        "skill, a comment or a script, and the relative-link, nav and `file:line` guards "
        "see none of those. A mention resolves to a tracked page at the repo root or under a "
        "role's own `docs/`. Test files are skipped because their fixtures name pages that "
        "never exist, and a test that reads a real page fails on its own when the page moves."
    ),
    files=_corpus,
    offence=_dead,
    red=(Subject("CLAUDE.md", "see `docs/no-such-page.md` first\n"),),
    green=(
        Subject("CLAUDE.md", "see `docs/deploy/deploying.md` first\n"),
        Subject("a.py", "# per docs/platform.md, the role's own page\n"),
        Subject("a.md", "every `docs/*.md` page and `docs/<page>.md`\n"),
    ),
    must_find=frozenset({"CLAUDE.md"}),
)
