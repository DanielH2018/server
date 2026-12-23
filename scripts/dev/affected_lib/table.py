"""The table of what each test module depends on, and which modules a diff can affect.

`affected_tests.py record` writes the table and `pytest_shard.py --changed-since` reads it. A
row says which tracked files a module's own run resolved, which directories it listed, which
paths it asked for and did not find, and through which pathspecs it read git's index.
`record.py` has how a row is measured, and `pathspec.py` how a pathspec is read and matched.

## How a change selects a module

- A modified or deleted file selects each module whose row holds it.
- An added or deleted file selects each module that listed the nearest directory the path
  sits in, and each module that read git's index through a pathspec the path matches. When
  the change creates or empties directories, each of them counts up to the first one both
  trees share.
- An added file selects each module that asked for that path, or for a directory above it,
  and did not find it.
  A module that asked for a path under a tracked file holds that file instead, so turning
  the file into a directory selects it. A row holds its import probes factored, as `Missing`
  says, so an added file also selects a module that probed the same module name under
  another of its import roots.
- A module with no row is always selected, and so is a module whose own file the diff
  changes.

## A table older or newer than the base

A table is recorded from one master commit, and the base of a diff can be older or newer than
that commit. A module whose file is not the blob its row was recorded from is selected
whatever the diff holds, and a module with no row is always selected, so neither side of that
gap leaves out a test module that was changed or added. A dependency a module gained or lost
through another file is not covered, and the nightly sweep finds it.

## When the table cannot answer

`select` answers with the whole census, and says why, when there is no usable table, when a
change touches something that decides what a run is (`FULL_SWEEP_PATHS`, a `conftest.py`),
and when a modified or deleted file is in no row at all. `load` calls a table unusable when
it is missing, unreadable, truncated, of another schema version or lacks a section. No row holding a file means either that no test reads it or that
the rows which would are older than the file, and the table cannot tell the two apart.

## What a row can miss

DECIDED: a row is compared with the pull request's own diff, not with every change since the
row was recorded. Six commits a day touch a file every module reads, so a rule that distrusted
a row after any such change would select the whole suite on almost every run. The cost is that
a module can gain a dependency on master after its row was recorded, and a pull request that
changes the dependency then leaves the module out. The nightly sweep in
`.github/workflows/pytest-sweep.yml` runs every module and catches it there. An edit to the
module's own file is the one change since the recording that does select it (ADR-0036).

A row also holds only what the recording host ran. A test that skips there and runs on a CI
runner reads files the row lacks, so `record.py` gives a module that skipped a test no row.

## The file

`affected_tests.py record` writes it and `lib/suite_tables.py` says where it is kept. One
JSON object. `version`, `recorded_at` and `commit` say which schema it has, when it was
recorded and from which commit. `modules` maps each module to the start of the git blob id its file had when its
row was recorded. `files`, `dirs` and `missing` each hold `[paths, readers]` pairs, where `readers`
indexes the sorted module names: paths read by the same modules share one pair, which is what
keeps about 550,000 path references under a megabyte. `missing_roots` and `missing_names` hold
the import roots and module names of each row's `Missing` in the same pairs, and `missing`
holds only the paths they do not account for. Factored, `missing` takes about 2 MB where its
paths took 19 MB (2026-12-17). `tree` holds the pathspecs through which modules read git's
index, in the same pairs, each as a list of its positive pathspec followed by its command's
excludes.
"""

import functools
import json
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

# Reach `scripts/lib`: a directly-invoked script gets only its own directory on sys.path.


from dev.affected_lib import pathspec
from lib import suite_tables
from lib.git import git

TABLE_PATH = suite_tables.affected_path()
SCHEMA_VERSION = 1

# A trailing `/` covers everything below a directory.
FULL_SWEEP_PATHS = (
    "pyproject.toml",
    "uv.lock",
    ".github/workflows/ci.yml",
    ".github/actions/",
    "scripts/lib/suite_tables.py",
    "scripts/dev/affected_tests.py",
    "scripts/dev/affected_lib/",
    "scripts/dev/pytest_shard.py",
)
_KINDS = ("files", "dirs", "missing", "missing_roots", "missing_names", "tree")
_STAMP_LENGTH = 12
# Longest first: `a/__init__.py` is the package probe for `a`, not a module named `__init__`.
_PROBE_SUFFIXES = ("/__init__.py", ".py")
_MODULE_PATH = re.compile(r"[A-Za-z_]\w*(?:/[A-Za-z_]\w*)*", re.ASCII)


def _probed_module(path: str) -> str | None:
    """The module path whose import probe `path` is, or None for a path no probe names."""
    for suffix in _PROBE_SUFFIXES:
        if path.endswith(suffix):
            return path.removesuffix(suffix)
    return None


def _deepest_root(module: str, roots: set[str]) -> str | None:
    head = module
    while "/" in head:
        head = head.rsplit("/", 1)[0]
        if head in roots:
            return head
    return "" if "" in roots else None


@functools.cache
def _probe_splits(path: str) -> tuple[tuple[str, str], ...]:
    """Every `(root, name)` whose import probe could be `path`."""
    splits = []
    for suffix in _PROBE_SUFFIXES:
        if not path.endswith(suffix):
            continue
        module = path.removesuffix(suffix)
        splits.append(("", module))
        splits += [
            (module[:at], module[at + 1 :])
            for at, char in enumerate(module)
            if char == "/"
        ]
    return tuple(splits)


@dataclass(frozen=True)
class Missing:
    """The paths a module asked for and did not find, with its import probes factored.

    The import system probes `<root>/<name>.py` and `<root>/<name>/__init__.py` for every
    module name in every directory on `sys.path`, so a row holds two paths per root and
    name. This holds both for every combination of `roots` and `names`, plus `paths`: a
    superset of what was recorded, which can only select more. A path without either suffix,
    such as a directory, stays in `paths` as recorded. Expanded, the probe
    `scripts/__init__.py` would hold the directory `scripts`, and `select` counts every
    directory above an added file as created.

    Attributes:
        roots: Directories where a standard-library module was probed, the repository root
            as `""`. The standard library fixes the set, so it moves only with the Python
            version and re-recording an unchanged row writes the same roots.
        names: Module paths probed under one of `roots`, such as `lib/git` for `lib.git`.
        paths: Recorded paths that no root and name account for.
    """

    roots: frozenset[str] = frozenset()
    names: frozenset[str] = frozenset()
    paths: frozenset[str] = frozenset()

    @classmethod
    def of(cls, paths: Iterable[str]) -> "Missing":
        """Factor recorded `paths`, holding each probe under its deepest root."""
        modules = {path: _probed_module(path) for path in paths}
        roots = {
            module.rpartition("/")[0]
            for module in modules.values()
            if module is not None
            and module.rpartition("/")[2] in sys.stdlib_module_names
        }
        names, left = set(), set()
        for path, module in modules.items():
            root = None if module is None else _deepest_root(module, roots)
            if module is not None and root is not None:
                name = module[len(root) + 1 :] if root else module
                if _MODULE_PATH.fullmatch(name):
                    names.add(name)
                    continue
            left.add(path)
        return cls(frozenset(roots), frozenset(names), frozenset(left))

    def __contains__(self, path: str) -> bool:
        return path in self.paths or any(
            root in self.roots and name in self.names
            for root, name in _probe_splits(path)
        )


@dataclass(frozen=True)
class Row:
    """What one test module depends on, as repo-relative posix paths.

    Attributes:
        files: Tracked files the module's run resolved.
        dirs: Tracked directories whose entries it read; the repository root is `""`.
        missing: Paths it asked for that did not exist. A path under a tracked file is
            held as that file.
        tree: The pathspecs through which it read git's index, which lists every tracked
            path; empty when it never read it, and `pathspec.WHOLE_INDEX` for a read that
            could list every path.
    """

    files: frozenset[str]
    dirs: frozenset[str]
    missing: Missing
    tree: frozenset[pathspec.Spec]


def parent_dirs(paths: Iterable[str]) -> set[str]:
    """Every directory that holds one of `paths`, the repository root included as `""`."""
    found = {""}
    for path in paths:
        while "/" in path:
            path = path.rsplit("/", 1)[0]
            if path in found:
                break
            found.add(path)
    return found


def tracked_blobs(repo: Path) -> dict[str, str]:
    """Each tracked path of the checkout at `repo`, with the blob id git's index holds for it."""
    listed = git("ls-files", "-s", "-z", cwd=repo).stdout
    return {
        path: meta.split()[1]
        for meta, _, path in (
            entry.partition("\t") for entry in listed.split("\0") if entry
        )
    }


@dataclass
class Table:
    """Each recorded module's row, and the module file it was recorded from.

    Attributes:
        rows: The row of each module that has one.
        stamps: The blob id each of those modules' files had when its row was recorded, cut
            to `_STAMP_LENGTH` characters.
        recorded_at: When the whole table was recorded, as an ISO 8601 time.
        commit: The commit it was recorded from.
        unusable: Why `load` could read no table, or "" when it read one.
    """

    rows: dict[str, Row] = field(default_factory=dict)
    stamps: dict[str, str] = field(default_factory=dict)
    recorded_at: str = ""
    commit: str = ""
    unusable: str = ""

    def current(self, module: str, blobs: dict[str, str]) -> bool:
        """Whether `module` has a row recorded from the file `blobs` holds for it."""
        return (
            module in self.rows
            and self.stamps[module] == blobs.get(module, "")[:_STAMP_LENGTH]
        )

    def put(self, module: str, row: Row, blob: str) -> None:
        """Store `row` as recorded from the module file whose blob id is `blob`."""
        self.rows[module], self.stamps[module] = row, blob[:_STAMP_LENGTH]

    def drop(self, module: str) -> None:
        self.rows.pop(module, None)
        self.stamps.pop(module, None)


@dataclass(frozen=True)
class Selection:
    """The modules a diff can affect.

    Attributes:
        modules: The modules to run, sorted.
        full: Whether `modules` is the whole census because the table could not answer.
        reason: One line saying what decided it.
    """

    modules: list[str]
    full: bool
    reason: str


def load(path: Path = TABLE_PATH) -> Table:
    """Read the table at `path`; one that cannot be used is empty and says why."""
    try:
        return _parse(path.read_bytes())
    except FileNotFoundError:
        why = "is not there"
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
    ) as exc:
        why = f"cannot be used ({type(exc).__name__}: {str(exc)[:100]})"
    return Table(unusable=f"{path.name} {why}")


def _parse(raw: bytes) -> Table:
    data = json.loads(raw)
    if data["version"] != SCHEMA_VERSION:
        raise ValueError(f"schema version {data['version']}, not {SCHEMA_VERSION}")
    if lacking := [kind for kind in _KINDS if kind not in data]:
        raise ValueError(f"no {', '.join(lacking)} section")
    names = sorted(data["modules"])
    sets: dict[str, dict[str, set]] = {
        kind: {n: set() for n in names} for kind in _KINDS
    }
    for kind in _KINDS:
        for paths, readers in data[kind]:
            if kind == "tree":
                paths = [pathspec.Spec(spec[0], tuple(spec[1:])) for spec in paths]
            for reader in readers:
                sets[kind][names[reader]].update(paths)

    def missing(name: str) -> Missing:
        return Missing(
            *(
                frozenset(sets[k][name])
                for k in ("missing_roots", "missing_names", "missing")
            )
        )

    rows = {
        name: Row(
            files=frozenset(sets["files"][name]),
            dirs=frozenset(sets["dirs"][name]),
            missing=missing(name),
            tree=frozenset(sets["tree"][name]),
        )
        for name in names
    }
    return Table(
        rows=rows,
        stamps=dict(data["modules"]),
        recorded_at=data["recorded_at"],
        commit=data["commit"],
    )


def _encoded(entry: str | pathspec.Spec) -> str | list[str]:
    if isinstance(entry, pathspec.Spec):
        return [entry.include, *entry.exclude]
    return entry


def _entries(row: Row, kind: str) -> frozenset[str] | frozenset[pathspec.Spec]:
    return {
        "files": row.files,
        "dirs": row.dirs,
        "missing": row.missing.paths,
        "missing_roots": row.missing.roots,
        "missing_names": row.missing.names,
        "tree": row.tree,
    }[kind]


def _pairs(rows: dict[str, Row], names: list[str], kind: str) -> list[list]:
    readers: dict[str | pathspec.Spec, list[int]] = {}
    for index, name in enumerate(names):
        for entry in _entries(rows[name], kind):
            readers.setdefault(entry, []).append(index)
    shared: dict[tuple[int, ...], list[str | pathspec.Spec]] = {}
    for entry, who in readers.items():
        shared.setdefault(tuple(who), []).append(entry)
    return sorted(
        [sorted(map(_encoded, entries)), list(who)] for who, entries in shared.items()
    )


def dump(table: Table, path: Path = TABLE_PATH) -> None:
    """Write `table` to `path`, one pair per line."""
    names = sorted(table.rows)

    def lines(items: list[list]) -> str:
        body = ",\n".join(json.dumps(item, separators=(",", ":")) for item in items)
        return f"[\n{body}\n]" if items else "[]"

    parts = [
        f'"version": {SCHEMA_VERSION}',
        f'"recorded_at": {json.dumps(table.recorded_at)}',
        f'"commit": {json.dumps(table.commit)}',
        '"modules": '
        + json.dumps(
            {n: table.stamps[n] for n in names}, indent=0, separators=(",", ": ")
        ),
    ]
    parts += [f'"{kind}": {lines(_pairs(table.rows, names, kind))}' for kind in _KINDS]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{\n" + ",\n".join(parts) + "\n}\n")


def _forces_full_sweep(path: str) -> bool:
    return path.rsplit("/", 1)[-1] == "conftest.py" or any(
        path.startswith(entry) if entry.endswith("/") else path == entry
        for entry in FULL_SWEEP_PATHS
    )


def select(
    table: Table,
    changes: list[tuple[str, str]],
    census: list[str],
    blobs: dict[str, str],
) -> Selection:
    """Pick the modules of `census` that `changes` can affect.

    Args:
        table: The recorded rows.
        changes: The diff as `(status, path)` pairs, where the status is git's letter: `A`
            for an added path, `D` for a deleted one, anything else for a modified one. A
            rename arrives as its `D` and `A` halves.
        census: Every test module in the tree the diff leads to.
        blobs: Every tracked path in that tree, with its blob id.
    """

    def whole(reason: str) -> Selection:
        return Selection(sorted(census), True, reason)

    if not table.rows:
        return whole(f"no usable table: {table.unusable or 'it has no rows'}")
    for _, path in changes:
        if _forces_full_sweep(path):
            return whole(f"{path} decides what a run is")

    modules = set(census)
    added = {path for status, path in changes if status == "A"}
    deleted = {path for status, path in changes if status == "D"}
    covered = set().union(*(row.files for row in table.rows.values()))
    for status, path in changes:
        if status != "A" and path not in covered and path not in modules:
            return whole(f"{path} is in no module's row")

    head_dirs = parent_dirs(blobs)
    base_dirs = parent_dirs((blobs.keys() - added) | deleted)
    membership = set()
    for path in added | deleted:
        while "/" in path:
            path = path.rsplit("/", 1)[0]
            membership.add(path)
            if path in head_dirs and path in base_dirs:
                break
        else:
            membership.add("")
    changed = {path for _, path in changes}
    listed = added | deleted
    created = added | {
        path.rsplit("/", depth)[0]
        for path in added
        for depth in range(1, path.count("/") + 1)
    }

    selected = {module for module in modules if not table.current(module, blobs)}
    unrecorded = len(modules - table.rows.keys())
    edited = len(selected) - unrecorded
    for module in modules - selected:
        row = table.rows[module]
        if (
            module in changed
            or not changed.isdisjoint(row.files)
            or not membership.isdisjoint(row.dirs)
            or any(spec.matches(path) for spec in row.tree for path in listed)
            or any(path in row.missing for path in created)
        ):
            selected.add(module)
    return Selection(
        sorted(selected),
        False,
        f"{len(changes)} changed path(s) select {len(selected)} of {len(modules)} modules, "
        f"{unrecorded} of them for having no row and {edited} for a module file that "
        "differs from the recorded one",
    )


def select_since(table: Table, base: str, census: list[str], repo: Path) -> Selection:
    """`select` over the diff from `base` to HEAD in the checkout at `repo`."""
    fields = git(
        "diff", "--name-status", "--no-renames", "-z", base, "HEAD", cwd=repo
    ).stdout.split("\0")
    changes = list(zip(fields[0::2], fields[1::2], strict=False))
    return select(table, changes, census, tracked_blobs(repo))
