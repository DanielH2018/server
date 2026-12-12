"""The closed citation grammar for the two fact stores.

A backticked span in a memory entry or a ``CLAUDE.md`` section is one of three things:
support (one of ``FORMS``), rejected (a ``file:line`` form, which drifts under every edit
above the line), or not a citation at all (a command, a flag, a bare word, a host:port).
The third case is ignored, never rejected: prose quotes commands constantly, and a lint
that flagged every backtick would be switched off within a day.

The grammar is closed on purpose. An unrecognised span is not support, so a new form is a
change here plus a paired test, never an ad-hoc regex in a caller.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path


from lib.git import git

FORMS = frozenset({"path", "symbol", "yaml", "test", "marker"})
# Pathspec magic, an escape or a glob class: `affected_lib/pathspec.py` reads each as the whole index.
_PATHSPEC_MAGIC = re.compile(r"[:\\\[]")
# The affected-test trace reads a command whose argv strace cut short (past 4096 items) as
# listing the whole index.
_SPECS_PER_CALL = 1000


@dataclass(frozen=True)
class Citation:
    form: str
    raw: str
    path: str
    selector: str


@dataclass(frozen=True)
class Rejected:
    raw: str
    reason: str


_FENCE = re.compile(r"```.*?```", re.DOTALL)
_SPAN = re.compile(r"`([^`\n]+)`")
_FILE = r"[\w.-]+(?:/[\w.-]+)+"  # at least one slash: a bare filename is not a claim about this tree

# Order matters: the first pattern to match decides the form.
_PATTERNS = (
    (
        "test",
        re.compile(
            rf"^(?P<path>{_FILE}\.py)::(?P<sel>[A-Za-z_]\w*(?:::[A-Za-z_]\w*)?)$"
        ),
    ),
    ("marker", re.compile(rf"^(?P<path>{_FILE}):DECIDED: (?P<sel>\S.*)$")),
    (
        "symbol",
        re.compile(
            rf"^(?P<path>{_FILE}\.py):(?P<sel>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)$"
        ),
    ),
    ("yaml", re.compile(rf"^(?P<path>{_FILE}\.ya?ml):(?P<sel>[\w-]+(?:\.[\w-]+)*)$")),
    ("path", re.compile(rf"^(?P<path>{_FILE}/?)$")),
)
_FILE_LINE = re.compile(r"^[\w./-]+\.[a-z][a-z0-9]*:\d+(?:-\d+)?$")


def spans(text: str) -> list[str]:
    """Every backticked span in ``text`` outside a fence, citation or not, in document order."""
    return _SPAN.findall(_FENCE.sub("", text))


def parse_citations(text: str) -> tuple[list[Citation], list[Rejected]]:
    """Every support citation and every rejected span in ``text``, in document order."""
    cites: list[Citation] = []
    rejects: list[Rejected] = []
    for raw in spans(text):
        if _FILE_LINE.match(raw):
            rejects.append(Rejected(raw, "file:line"))
            continue
        for form, pattern in _PATTERNS:
            m = pattern.match(raw)
            if m:
                path = m.groupdict().get("path") or ""
                cites.append(
                    Citation(
                        form,
                        raw,
                        path,
                        m.group("sel") if "sel" in m.groupdict() else "",
                    )
                )
                break
    return cites, rejects


# A test node id in prose, the one citation shape the operator docs and ``CLAUDE.md`` share.
# Looser than the ``test`` form above on purpose, because it serves a different reader: a
# runtime module cites its sibling test from a docstring or a comment, with no backticks and
# by bare filename, and the caller resolves that filename relative to the citing file. The
# path half must end in ``.py``, which keeps ``host:port`` and ``key::value`` prose out. The
# test half must start with ``test_``, so a fixture cited by node id (``conftest.py::seq``)
# is not a claim that a test exists.
_PROSE_NODE = re.compile(r"([\w.][\w./-]*\.py)::(test_\w+)")


def node_citations(text: str) -> list[tuple[str, str]]:
    """Every ``(path, test_name)`` node id cited in ``text``, fenced or not, in order.

    Unlike ``parse_citations`` this reads inside fences: a fenced example of the ``test``
    form still names a real test, and renaming that test should fail the doc guard.
    """
    return _PROSE_NODE.findall(text)


# The scanners below serve the operator-docs guards under ``tests/repo/``, not the
# facts store. None of them feeds ``parse_citations``. A ``file:line`` span is support there
# and rejected here, because a line number in a long-lived runbook is still a claim that the
# file exists, while a ``CLAUDE.md`` section's support has to hash stably.
#
# DECIDED: no repo-root prefix is required. Requiring one ("ansible/...", "scripts/...")
# matched 4 citations in the whole tree, because the docs overwhelmingly cite from context --
# `k8s/roles/volume-snapshot/defaults/main.yml:12`, `land_tags.py:40`. A guard that checks four
# things is a guard that passes vacuously, which is why the guard asserts a citation count.
# The extension must begin with a letter, which is what keeps `127.0.0.1:3100` and
# `10.0.0.240:51820` from parsing as a file called `127.0.0.` with extension `1`. Four role
# docs and two networking docs cite host:port pairs exactly that way.
_LINE_NUMBERED = re.compile(r"`([\w.][\w./-]*\.([a-z][a-z0-9]*)):\d+(?:-\d+)?`")


def line_numbered_citations(
    text: str, extensions: frozenset[str] | set[str]
) -> list[str]:
    """Every backticked ``path:line`` in ``text`` whose extension is in ``extensions``.

    The caller passes the extensions its tree holds, so a citation of another repository's
    file (upstream Longhorn's ``deltablock.go:117``) is not read as a claim about this one.
    """
    return [path for path, ext in _LINE_NUMBERED.findall(text) if ext in extensions]


# A bare `tests/<group>/<file>.py` citation is a claim about this tree, so it is exempt from the
# line-number rule.
_GUARD_PATH = re.compile(
    r"`(hosts/tests/[\w./-]+\.py|tests/(?:deploy|k8s|longhorn|repo|services|staging)/[\w./-]+\.py)"
    r"(?::\d+(?:-\d+)?|::[\w\[\]:.-]+)?`"
)


def guard_path_citations(text: str) -> list[str]:
    """Every backticked ``tests/...py`` or ``hosts/tests/...py`` in ``text``."""
    return _GUARD_PATH.findall(text)


# The mention must start a path, so a role page such as `k8s/roles/x/docs/a.md` is not read as a root page,
# and a glob (`docs/*.md`) or a placeholder (`docs/<page>.md`) holds a character the path cannot.
_DOCS_MENTION = re.compile(
    r"(?<![\w./<>{}*$-])(docs/[\w-]+(?:/[\w.-]+)*\.md)\b(?!\.\w)"
)


def docs_path_mentions(text: str) -> list[str]:
    """Every ``docs/...md`` path ``text`` names, backticked or bare, in order of appearance.

    Unlike the line-numbered grammar this needs no line number: a doc page is moved far
    more often than it is planned, so a bare mention of one is a claim about this tree.
    """
    return _DOCS_MENTION.findall(text)


# Needs no backticks: it guards a `{% from '<macro>.yml.j2' import ... %}` line inside a fence.
_MACRO = re.compile(r"\b((?:[a-z0-9_-]+/)?[a-z0-9_-]+\.yml\.j2)\b")


def macro_citations(text: str) -> list[str]:
    """Every ``[dir/]<name>.yml.j2`` named in ``text``, fenced or not, in order."""
    return _MACRO.findall(text)


# A backticked .md path with a slash, then the part name in italics; a bare CLAUDE.md or bold span
# is no pointer.
_HEADING_POINTER = re.compile(
    rf"`(?P<doc>{_FILE}\.md)`(?:,|'s| →)?\s+\(?(?<!\*)\*(?!\*)(?P<part>[^*]{{3,90}})\*(?!\*)"
)
_BOLD = re.compile(r"\*\*([^*]{3,160})\*\*")


def heading_pointers(text: str) -> list[tuple[str, str]]:
    """Every ``(doc, part)`` pointer in ``text`` outside a fence, in document order."""
    found = _HEADING_POINTER.finditer(_FENCE.sub("", text))
    return [(m["doc"], m["part"]) for m in found]


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("`", "").replace("*", "")).strip(" .:")


def names_a_part(part: str, doc_text: str) -> bool:
    """Whether ``doc_text`` holds a heading or a bold lead-in whose text contains ``part``.

    Backticks, emphasis marks and line breaks are ignored on both sides, and so is a
    trailing period or colon. A pointer may shorten the heading it names, so containment
    is enough. Text that appears only in a paragraph names no part.
    """
    parts = [s.heading for s in sections("", doc_text)] + _BOLD.findall(doc_text)
    wanted = _plain(part)
    return any(wanted in _plain(p) for p in parts)


# A paragraph or bullet that opens with this string is history: a deliberate statement about
# something that no longer holds ("retired 2026-08-14", "went on 2026-09-28"). Rules that read
# prose for a claim about THIS tree skip it -- `retired-host`, `version-as-fact` and
# `vanished-identifier` in `lint.py` -- because the sentence is correct exactly when the thing
# it names is gone. The wg-easy role's doc opened a bullet this way before any rule read it, so
# the convention is adopted rather than invented. The bold need not close after the dash.
HISTORY_MARKER = "**HISTORY —"

# A hook rewrites a generated block, so a pin it names is never stale.
GENERATED_BLOCK = re.compile(r"<!-- generated_from:.*?<!-- /generated_from -->", re.S)

_LIST_ITEM = re.compile(r"(?:[-*+]|\d+[.)])\s+")


def mask_history(text: str) -> str:
    """``text`` with every history paragraph or bullet blanked out, line breaks kept.

    A bullet runs from its marker line through every following line indented deeper than the
    marker, blank lines included, so its continuation lines and nested bullets are history
    too. A paragraph runs from its first line to the next blank line or list item. Only a
    block that OPENS with ``HISTORY_MARKER`` is history; the marker mid-sentence is prose.
    """
    out: list[str] = []
    prev_blank = True
    # The open history block as (is_bullet, indent), or None outside one.
    hist: tuple[bool, int] | None = None
    for line in text.split("\n"):
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        item = _LIST_ITEM.match(stripped)
        if hist is not None:
            is_bullet, hist_indent = hist
            if is_bullet:
                ended = bool(stripped) and indent <= hist_indent
            else:
                ended = not stripped or bool(item)
            if ended:
                hist = None
            else:
                out.append(re.sub(r"\S", " ", line))
                prev_blank = not stripped
                continue
        opener = stripped[item.end() :] if item else (stripped if prev_blank else "")
        if opener.startswith(HISTORY_MARKER):
            hist = (bool(item), indent)
            out.append(re.sub(r"\S", " ", line))
        else:
            out.append(line)
        prev_blank = not stripped
    return "\n".join(out)


@dataclass(frozen=True)
class Section:
    """A logical unit of documentation: a heading and the text up to the next heading."""

    key: str
    """<doc path>#<heading text>; "<doc path>#" for text before the first heading."""

    heading: str
    """The heading text, or empty string for preamble."""

    body: str
    """Text under the heading, up to (not including) the next heading of any level."""


_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
_CLOSER = re.compile(r"\s+#+$")


def sections(doc_path: str, text: str) -> list[Section]:
    """Split ``text`` at its headings; a section's body ends at the next heading of any level.

    Ownership is by leaf: an atom cited under a subheading belongs to that subheading alone,
    never to the heading it nests under. Every atom in the document has exactly one owning
    unit — the innermost section it appears in — so the key ``<doc>#<heading>`` names both
    the unit the fact tools key a section by and the section a reader actually opens for it. A
    renamed heading is a new unit, since nobody can tell a rename from a deletion by reading
    the text.

    A trailing ATX closer (``## Title ##``) is not heading text, the same as in Markdown:
    the key is ``<doc>#Title`` whether or not the author closed the heading.
    """
    # Mask fenced blocks to avoid matching # lines inside them, while preserving positions.
    masked = _FENCE.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
    heads = list(_HEADING.finditer(masked))
    out: list[Section] = []
    if not heads or heads[0].start() > 0:
        end = heads[0].start() if heads else len(text)
        out.append(Section(f"{doc_path}#", "", text[:end]))
    for i, h in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        body = text[h.end() : end].lstrip("\n")
        heading = _CLOSER.sub("", h.group(2))
        out.append(Section(f"{doc_path}#{heading}", heading, body))
    return out


_FRONTMATTER = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)


def has_prose(section: Section) -> bool:
    """Whether ``section`` holds any text a citation could support.

    A heading with nothing under it holds none: a title, or a parent whose text all sits
    under its subheadings. Neither does a preamble that is only the file's YAML
    frontmatter, which every rule under ``.claude/rules/`` opens with, nor a section that is
    only a ``GENERATED_BLOCK``: its generator keeps it true, and nobody edits it to cite.
    """
    body = GENERATED_BLOCK.sub("", section.body)
    if not section.heading:
        body = _FRONTMATTER.sub("", body, count=1)
    return bool(body.strip())


def is_fact_doc(path: str) -> bool:
    """Whether the repo-relative ``path`` is an instruction file that fact support reads.

    The set is every ``CLAUDE.md``, the rules under ``.claude/rules/``, each skill's
    ``SKILL.md`` and the agents under ``.claude/agents/``: the files a session loads as
    instructions. The lint, the notice and the replay all read this one definition.
    """
    parts = path.split("/")
    name = parts[-1]
    if name == "CLAUDE.md":
        return True
    if parts[0] != ".claude" or not name.endswith(".md"):
        return False
    if parts[1:-1] in (["rules"], ["agents"]):
        return True
    return len(parts) > 3 and parts[1] == "skills" and name == "SKILL.md"


_NOT_LIVE = (
    "docs/archive/",
    "docs/adr/",
    "docs/target-architecture/",
    "docs/reference/",
    "docs/assets/",
)


def is_live_doc(path: str) -> bool:
    """Whether the repo-relative ``path`` is hand-written prose about the tree as it is.

    True for a Markdown file that is no instruction file and sits outside the trees that
    describe the repo as it was or that a generator writes. A README, a runbook under
    ``docs/`` and a role's own ``docs/`` page all count.
    """
    return (
        path.endswith(".md")
        and not is_fact_doc(path)
        and not path.startswith(_NOT_LIVE)
    )


def repo_docs(repo: Path) -> list[Path]:
    """Every TRACKED instruction file under ``repo``, as ``is_fact_doc`` defines one.

    ``git ls-files`` rather than ``rglob``: a worktree session has other sessions' full
    checkouts under ``.claude/worktrees/``, and a walk would grade this commit against them.
    """
    listed = git("ls-files", "-z", "--", "*.md", cwd=repo).stdout
    return [repo / p for p in sorted(listed.split("\0")) if p and is_fact_doc(p)]


def tracked_files(repo: Path, pathspecs: Iterable[str] | None = None) -> frozenset[str]:
    """Every path ``git ls-files`` lists, repo-relative with forward slashes.

    This is the one call every support check runs against: a citation names support only
    when it names something in this set, so an untracked or gitignored file reads the same
    on every checkout, never just the one that happens to have it on disk.

    Args:
      repo: the repository to list.
      pathspecs: list only the tracked paths these git pathspecs match, such as the paths a
        doc cites or ``*.md``. A spec holding ``:``, ``[`` or ``\\``, a ``.`` or ``..``
        component, or a leading or doubled ``/`` is dropped, because git reads it as magic
        or never lists such a path; no spec left lists nothing. None lists the whole index,
        which makes the affected-test table select the caller's tests on every added file.
    """
    if pathspecs is None:
        batches = [[]]
    else:
        specs = sorted({p for p in pathspecs if _spellable(p)})
        batches = [
            ["--", *specs[i : i + _SPECS_PER_CALL]]
            for i in range(0, len(specs), _SPECS_PER_CALL)
        ]
    return frozenset(
        p
        for batch in batches
        for p in git("ls-files", "-z", *batch, cwd=repo).stdout.split("\0")
        if p
    )


def _spellable(spec: str) -> bool:
    """Whether ``spec`` is a plain path or glob that a tracked path could match."""
    parts = spec.removesuffix("/").split("/")
    return (
        bool(spec)
        and not _PATHSPEC_MAGIC.search(spec)
        and not {"", ".", ".."} & set(parts)
    )


def in_tree(c: Citation, tracked: frozenset[str]) -> bool:
    """Whether ``c`` is support at all: whether it names a tracked file or directory.

    A citation is support only when it names a tracked file or a directory holding one, so an
    untracked or gitignored file is prose, not a broken fact — neither an error nor a warning.
    A directory citation missing its trailing slash (``d/sub`` rather than ``d/sub/``) still
    counts here, so the ``dir-without-slash`` lint rule sees it and can flag the missing
    slash; ``git ls-files`` never lists a bare directory, so this is the one non-exact match
    the non-slash branch needs. A rejected form stays rejected whatever its prefix: a line
    number is a claim about THIS tree however it is spelled.
    """
    if c.path.endswith("/"):
        return any(p.startswith(c.path) for p in tracked)
    return c.path in tracked or any(p.startswith(c.path + "/") for p in tracked)


Citations = dict[str, list[Citation]]
"""Every section's in-tree citations keyed by unit: one parse of the docs, shared by its readers."""


def repo_citations(repo: Path) -> Citations:
    """Every section's IN-TREE citations, keyed by unit.

    An out-of-tree span (``origin/master``, an untracked or gitignored file) parses as a path
    citation but is not support, so it is dropped. A section that cites nothing maps to an
    empty list. A section with no prose (``has_prose``) is left out: it has nothing to bind,
    so counting it as uncited would rank a title above the sections a reader can act on.
    """
    out: dict[str, list[Citation]] = {}
    for doc in repo_docs(repo):
        rel = doc.relative_to(repo).as_posix()
        cited = {
            sec.key: parse_citations(sec.body)[0]
            for sec in sections(rel, doc.read_text(encoding="utf-8"))
            if has_prose(sec)
        }
        tracked = tracked_files(repo, (c.path for cs in cited.values() for c in cs))
        for key, cites in cited.items():
            out[key] = [c for c in cites if in_tree(c, tracked)]
    return out
