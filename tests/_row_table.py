"""The row harness both property tables share: one verdict, and the textual census row type.

A policy-shaped guard is a selector, a predicate and a floor that stops the census passing over
nothing. Written as its own file, each guard restated the walk, the floor, the offender report
and the red-proof pair. As a row, the selector and the predicate are the row's own code and
everything else is here once.

Three tables use it:

- `tests/k8s/rendered_properties/_property_table.py` selects from the rendered k8s manifests. Its `check`
  ends in `verdict` below.
- `Census` below selects from the tracked tree: `git ls-files` or `role_dirs()`. Its rows live
  in `tests/repo/test_census_rows_*.py`, one file per domain, because
  `TEST_CAP` in `_ratchet.py` caps any one module.
- `tests/_runbook_rule.py` selects the units of one Markdown section of an operator-only
  runbook. Its rows live in `tests/repo/census_rows/test_runbook_rules.py`.

What a row buys over a file:

- **The subject leaving fails the row.** A selector that matches nothing reports
  `subject gone: delete this row` rather than passing over an empty census. That is the
  retirement rule in `.claude/rules/python-layout.md`, enforced instead of remembered.
- **The floor and the named members are data.** `min_matches` catches a census that shrank.
  `must_find` names the members a row exists for, so the failure says which one went.
  A row whose subject is a match inside a file rather than the file sets `count`, and then
  the floor counts matches and only a file holding one is a member.
- **The red proof is mandatory.** A row cannot be built without `red` (subjects the predicate
  must flag) and `green` (subjects it must pass), and each table runs both for every row.
- **An exemption carries its reason, and a stale one fails.** `allow` maps a key to why it is
  exempt. A key that no longer matches, or no longer offends, is reported for removal.

Run: uv run pytest tests/repo/census_rows/test_row_table.py
"""

import ast
import contextlib
import hashlib
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache, lru_cache, partial
from pathlib import Path
from types import MappingProxyType

from _helpers import REPO
from lib.proc_testing import run


def verdict(
    name: str,
    reason: str,
    found: Mapping[str, int],
    offenders: Iterable[tuple[str, str]],
    *,
    min_matches: int,
    must_find: frozenset[str],
    allow: Mapping[str, str],
) -> list[str]:
    """Every problem a row has, or [] when it holds.

    `found` counts the matches per key. `offenders` pairs each offending key with the report
    line for it; an allowed key's lines are dropped here, not by the caller.
    """
    matches = sum(found.values())
    if not matches:
        return [f"{name}: subject gone: delete this row (the selector matched nothing)"]

    offenders = list(offenders)
    problems = []
    if matches < min_matches:
        problems.append(
            f"{name}: {matches} matches, floor is {min_matches} — coverage shrank, "
            "or the selector broke"
        )
    if missing := sorted(must_find - found.keys()):
        problems.append(f"{name}: never matched {missing}")
    for key in sorted(allow.keys() - {key for key, _ in offenders}):
        problems.append(
            f"{name}: allow entry {key!r} is stale (no longer matched or no longer "
            "offending) — remove it"
        )
    problems += [f"{name}: {line}" for key, line in offenders if key not in allow]
    if problems:
        problems.append(f"  why the property holds: {reason}")
    return problems


class Subject:
    """One tracked file: its repo-relative path, and its text read on first use.

    A row that judges the path alone never reads the file. A fixture passes `text` in.
    """

    def __init__(self, rel: str, text: str | None = None):
        self.rel = rel
        self._text = text

    @property
    def text(self) -> str:
        if self._text is None:
            self._text = (REPO / self.rel).read_text(errors="replace")
        return self._text


Files = Callable[[], Iterable[str | Subject]]

Offence = Callable[[Subject], list[str]]

Spread = Callable[[Sequence[tuple[object, Callable[[], dict]]]], Iterable[dict]]


def lines_matching(pattern: re.Pattern[str]) -> Offence:
    """An offence reporting every line `pattern` matches, by number."""

    def offence(subject: Subject) -> list[str]:
        return [
            f"line {n}: {line.strip()}"
            for n, line in enumerate(subject.text.splitlines(), 1)
            if pattern.search(line)
        ]

    return offence


def text_lacks(needle: str, what: str) -> Offence:
    """An offence for the positive half of a pair: the file must still contain `needle`."""

    def offence(subject: Subject) -> list[str]:
        return [] if needle in subject.text else [f"no longer {what}"]

    return offence


@dataclass(frozen=True)
class Census:
    name: str
    reason: str
    files: Files
    offence: Offence
    # Every `red` subject must be flagged and every `green` one must pass.
    red: tuple[Subject, ...]
    green: tuple[Subject, ...]
    min_matches: int = 1
    must_find: frozenset[str] = frozenset()
    allow: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    # None counts every selected file once; a file holding no match is not a member.
    count: Callable[[Subject], int] | None = None


@cache
def _ls_files(pathspecs: tuple[str, ...]) -> tuple[str, ...]:
    listed = run(["git", "ls-files", "-z", "--", *pathspecs], cwd=REPO, check=True)
    return tuple(rel for rel in listed.stdout.split("\0") if rel)


def tracked(*pathspecs: str) -> list[str]:
    """Every tracked path matching a git pathspec, sorted. `*` crosses `/` in a pathspec.

    `git ls-files` rather than a glob: a glob walks whatever is on disk, which includes the
    sibling checkouts under `.claude/worktrees/` and a retired role's `__pycache__` shell.
    """
    return sorted(_ls_files(pathspecs))


def check(row: Census, files: Iterable[str | Subject] | None = None) -> list[str]:
    """Every problem `row` has over the tree, or over `files` when a test passes them in."""
    found: dict[str, int] = {}
    offenders = []
    for item in row.files() if files is None else files:
        subject = item if isinstance(item, Subject) else Subject(item)
        if hits := 1 if row.count is None else row.count(subject):
            found[subject.rel] = hits
        offenders += [
            (subject.rel, f"{subject.rel}: {hit}") for hit in row.offence(subject)
        ]
    return verdict(
        row.name,
        row.reason,
        found,
        offenders,
        min_matches=row.min_matches,
        must_find=row.must_find,
        allow=row.allow,
    )


def proof_problems(row: Census) -> list[str]:
    """The red/green pair: a red subject the row passes, or a green one it flags."""
    problems = [f"red {s.rel!r} passed" for s in row.red if not row.offence(s)]
    problems += [
        f"green {s.rel!r} flagged: {hits}"
        for s in row.green
        if (hits := row.offence(s))
    ]
    if not row.red or not row.green:
        problems.append("a row needs at least one red and one green subject")
    return problems


# Rows that share one census's parse
#
# Every row of `scripts/tests/test_census_rows_test_*.py` reads the same modules, and parsing
# was 5.15s of the 9.23s one row took over 1620 of them. `share` makes those rows judge
# a module together. The first shared row to ask about a module runs every shared row's offence
# on it from one tree, keeps only their hits, and drops the tree.
#
# DECIDED: keep each module's hits, not its tree. Holding every tree cut the two census files
# from 11.7s to 8.4s but held 618 MiB per process (measured 2026-10-29, 1624 modules), and
# dropping the trees did not lower RSS: pymalloc keeps the freed arena pages resident.
# An LRU of trees never hits, because each row sweeps the census in the same order. The hits
# are a few strings per module.

# The slices `Sharing.prebuild` cuts the census into under xdist: several per worker, so a
# worker that finishes early takes another slice rather than idling.
PREBUILD_CHUNKS = 16


def _digest(rel: str, text: str) -> tuple[str, bytes]:
    return rel, hashlib.blake2b(text.encode(), digest_size=16).digest()


@dataclass
class Sharing:
    """One process's shared rows, the hits they found, and the trees still to be read.

    The census files use the one instance below. A test builds its own, so its toy rows never
    run over the real census.
    """

    # Each shared row's own offence, by row name.
    offences: dict[str, Offence] = field(default_factory=dict)
    selectors: list[Files] = field(default_factory=list)
    census: frozenset[str] | None = None
    # Keyed on path and a digest of text: two fixtures can share a path.
    hits: dict[tuple[str, bytes], dict[str, tuple[str, ...] | Exception]] = field(
        default_factory=dict
    )
    held: dict[str, ast.Module | None] = field(default_factory=dict)

    def share(self, rows: Iterable[Census]) -> tuple[Census, ...]:
        """`rows`, each judging a subject through the hits every shared row finds in one pass.

        Call it on a census file's rows at import. A row's offence still runs on its own `red`
        and `green` subjects, through the same pass the census takes.
        """
        rows = tuple(rows)
        self.census = None
        for row in rows:
            self.offences[row.name] = row.offence
            if row.files not in self.selectors:
                self.selectors.append(row.files)
        return tuple(
            replace(row, offence=partial(self._hits, row.name)) for row in rows
        )

    def _hits(self, name: str, subject: Subject) -> list[str]:
        if isinstance(found := self._find_hits(subject)[name], Exception):
            raise found
        return list(found)

    def _find_hits(self, subject: Subject) -> dict[str, tuple[str, ...] | Exception]:
        text = subject.text
        hits = self.hits.setdefault(_digest(subject.rel, text), {})
        if missing := [other for other in self.offences if other not in hits]:
            self.held.setdefault(text, None)
            try:
                for other in missing:
                    try:
                        hits[other] = tuple(self.offences[other](subject))
                    # A red subject for a textual row need not parse; only that row's own verdict
                    # may fail.
                    except Exception as error:
                        hits[other] = error
            finally:
                self.held.pop(text, None)
        return hits

    def prebuild(self, spread: Spread | None = None) -> None:
        """Find every shared row's hits on every census module now, before any test runs.

        Without it the first census file to run in a process pays the whole pass, about 8s,
        and its sibling about 0.05s, so neither file's `--durations` is its own. An
        offence that raises is kept as that row's hit, for its own test to report.

        Args:
            spread: Takes `builds()` and returns their values, as `render_share.spread` does
                over a run's workers. A slice it leaves out is found by the first test to ask.
                None finds every hit in this process.
        """
        if spread is None:
            self._hits_of(sorted(self._census()))
            return
        for found in spread(self.builds()):
            self.hits.update(found)

    def builds(self) -> list[tuple[object, Callable[[], dict]]]:
        """`PREBUILD_CHUNKS` slices of the census as `(key, compute)`, none without a shared row."""
        if not self.offences:
            return []
        rows = sorted(self.offences)
        census = sorted(self._census())
        return [
            (["census-hits", rows, part], partial(self._hits_of, part))
            for part in (census[i::PREBUILD_CHUNKS] for i in range(PREBUILD_CHUNKS))
        ]

    def _hits_of(self, rels: list[str]) -> dict[tuple[str, bytes], dict]:
        """Every shared row's hits on each module in `rels`, keyed as `hits` is."""
        found = {}
        try:
            for rel in rels:
                subject = Subject(rel)
                found[_digest(rel, subject.text)] = self._find_hits(subject)
        finally:
            # A census module read ahead for an import may belong to another worker's slice,
            # whose hits arrive pickled, so nothing here would ever release its tree.
            self.held.clear()
        return found

    def _census(self) -> frozenset[str]:
        if self.census is None:
            self.census = frozenset(
                item.rel if isinstance(item, Subject) else item
                for files in self.selectors
                for item in files()
            )
        return self.census

    def parse(self, source: str) -> ast.Module:
        """The AST of `source`: the tree held for it while a shared pass needs it, else a new one."""
        tree = self.held.get(source)
        if tree is None:
            tree = ast.parse(source)
            if source in self.held:
                self.held[source] = tree
        return tree

    def parse_ahead(self, path: Path, source: str) -> ast.Module:
        """`parse` for a module read because another imports it.

        A shared census module whose own hits are not found yet keeps the tree until they are,
        so reading it early does not cost it a second parse.
        """
        tree = self.parse(source)
        if path.is_relative_to(REPO):
            rel = path.relative_to(REPO).as_posix()
            if _digest(rel, source) not in self.hits and rel in self._census():
                self.held[source] = tree
        return tree


# Two trees: the module being judged, and one it imports that `parse_ahead` read.
@lru_cache(maxsize=2)
def nodes(tree: ast.Module) -> tuple[ast.AST, ...]:
    """Every node of `tree` in `ast.walk`'s order, walked once for all the rows that ask."""
    found: list[ast.AST] = [tree]
    for node in found:
        for name in node._fields:
            value = getattr(node, name, None)
            if isinstance(value, ast.AST):
                found.append(value)
            elif isinstance(value, list):
                found += [item for item in value if isinstance(item, ast.AST)]
    return tuple(found)


_SHARING = Sharing()
share = _SHARING.share
parse = _SHARING.parse
parse_ahead = _SHARING.parse_ahead


# The two below leave a failure's hits unfound, so the first test to need them finds them again and
# reports the error itself, rather than ending a collection hook in an INTERNALERROR.
def shared_row_builds() -> list[tuple[object, Callable[[], dict]]]:
    """The census slices to build before any test runs, none unless a census file shared rows."""
    with contextlib.suppress(Exception):
        return _SHARING.builds()
    return []


def prebuild_shared_rows(spread: Spread) -> None:
    """Find the shared rows' hits over the census, when an imported census file shared rows.

    Args:
        spread: As in `Sharing.prebuild`. The caller passes it because `render_share`
            imports the renderer, and each module this one imports widens the `files` of
            every prek hook that runs a census file.
    """
    with contextlib.suppress(Exception):
        _SHARING.prebuild(spread)
