"""Run one test module under `strace` and reduce what it touched to a table row.

Each module runs in its own pytest process. A shared process would hide a dependency behind a
cache: the second module to need a parsed file or an imported helper finds it in memory and
reads nothing. Alone, a module pays for every read it depends on.

The run blocks the `render_share` plugin. Its collection hook renders every k8s role once any
collected module has imported `_k8s_render`, so a module that renders one role would read
every role's files, and a change to any role would select it. Blocked, a module renders only
what its tests ask for, and one that reads `rendered_docs()` still reads every role.

It blocks `heavy_first` too. That plugin orders a run's modules, which changes no result, and
its imports would put `lib/gh.py` in every row.
"""

import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Reach `scripts/dev` and `scripts/lib`: a directly-invoked script gets only its own directory on sys.path.


from dev.affected_lib import pathspec, trace, traced_pytest
from dev.affected_lib.table import Missing, Row, Table, parent_dirs
from lib.facts.citations import tracked_files
from lib.git import git_stdout

MODULE_TIMEOUT_SECONDS = 300
_PYTEST_NO_TESTS_COLLECTED = 5
# The import system asks for a compiled module under eight names in every package directory.
_NEVER_TRACKED_SUFFIXES = (".so", ".pyc")
_SKIPPED = re.compile(r"\b\d+ skipped\b")


def _is_utf8(path: str) -> bool:
    """Whether `path` names no undecodable byte, which the JSON table could not hold."""
    try:
        path.encode()
    except UnicodeEncodeError:
        return False
    return True


def reduce(
    touched: trace.Touched,
    harness_listed: set[str],
    repo: Path,
    tracked: frozenset[str],
) -> Row:
    """Keep what `touched` says about the tracked tree under `repo`.

    A missing path with a byte that is not UTF-8 is dropped: `json.dumps` writes its
    surrogate as a lone `\\udcXX` escape, which strict JSON parsers reject, and git reports
    no change name such a row could match.

    A tracked file a git command could have read at a revision counts as a file the run
    resolved. Its pathspec joins the row's `tree` too, so a path added later that matches it
    selects the module.

    A missing path under a tracked file is recorded as that file: the path can only come to
    exist once the file becomes a directory, and that change adds a path below the file.

    Args:
        touched: The parsed trace of one module's run.
        harness_listed: Directories only the import system or the collector listed, which
            are dropped from the traced command's own listings.
        repo: The checkout the module ran in.
        tracked: Every tracked path in it.
    """
    root = str(repo)
    tracked_dirs = parent_dirs(tracked)

    def relative(path: str) -> str | None:
        if path == root:
            return ""
        return path[len(root) + 1 :] if path.startswith(root + "/") else None

    def recorded_as(rel: str) -> str | None:
        """What to record for `rel`, a path that was not found, or None to keep nothing.

        That is the tracked file above `rel` when there is one, else `rel` itself when the
        nearest directory that exists above it is a tracked one.
        """
        if "__pycache__" in rel.split("/") or rel.endswith(_NEVER_TRACKED_SUFFIXES):
            return None
        above = rel
        while "/" in above:
            above = above.rsplit("/", 1)[0]
            if above in tracked:
                return above
            if (repo / above).is_dir():
                return rel if above in tracked_dirs else None
        return rel

    listed = set()
    for pid, dirs in touched.listed.items():
        listed |= dirs - harness_listed if pid == touched.root_pid else dirs
    reads = {relative(path) for path in touched.reads}
    missing = {
        kept
        for path in map(relative, touched.missing)
        if path and path not in tracked and _is_utf8(path)
        if (kept := recorded_as(path))
    }
    at_revision = pathspec.read_at_revision(touched.head_reads, root)
    return Row(
        files=frozenset(
            path
            for path in tracked
            if path in reads or any(spec.matches(path) for spec in at_revision)
        ),
        dirs=frozenset(tracked_dirs.intersection(relative(path) for path in listed)),
        missing=Missing.of(missing),
        tree=pathspec.collapsed(
            pathspec.listed_by(touched.index_reads, root) | at_revision
        ),
    )


def record_module(
    module: str, repo: Path, tracked: frozenset[str], git_dir: str
) -> Row | str:
    """Trace `module`'s own pytest run and return its row, or the reason it has none.

    A module whose run fails or times out gets no row, because a failing run stops early and
    reads less than a passing one. A module that skipped a test gets none either: the skipped
    test may run on a CI runner, and what it reads there is in no trace taken here.
    """
    with tempfile.TemporaryDirectory(prefix="affected-") as scratch:
        log, listings = Path(scratch, "strace.log"), Path(scratch, "listings.log")
        command = [
            "strace", "-f", "-y", "-qq", "--seccomp-bpf", "-s", "4096",
            "-e", f"trace={trace.SYSCALLS}", "-e", "signal=none", "-o", str(log),
            sys.executable, traced_pytest.__file__, "-n0", "-q", "-p", "no:cacheprovider",
            "-p", "no:render_share", "-p", "no:heavy_first", module,
        ]  # fmt: skip
        try:
            proc = subprocess.run(
                command,
                cwd=repo,
                env=os.environ | {traced_pytest.LOG_ENV: str(listings)},
                capture_output=True,
                text=True,
                timeout=MODULE_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            return f"timed out after {MODULE_TIMEOUT_SECONDS}s"
        summary = (proc.stdout.strip().splitlines() or [""])[-1]
        if proc.returncode not in (0, _PYTEST_NO_TESTS_COLLECTED):
            return f"pytest exit {proc.returncode}"
        if _SKIPPED.search(summary):
            return "skipped a test on this host"
        with log.open(errors="surrogateescape") as lines:
            touched = trace.parse(lines, str(repo), git_dir)
        harness = traced_pytest.harness_only(
            listings.read_text() if listings.exists() else ""
        )
    return reduce(touched, harness, repo, tracked)


def refresh(
    table: Table,
    queue: list[str],
    repo: Path,
    *,
    jobs: int = 4,
    record: Callable[[str, Path, frozenset[str], str], Row | str] = record_module,
) -> tuple[list[str], dict[str, str]]:
    """Record the modules of `queue` into `table`, in order, `jobs` at a time.

    A module whose run is refused loses its row, so the selection runs it on every pull
    request until a later run records it.

    Args:
        table: The table to update in place.
        queue: The modules to record.
        repo: The checkout to run in.
        jobs: How many modules to trace at once.
        record: Traces one module, as `record_module` does.

    Returns:
        The modules recorded, and for each refused module the reason it has no row.
    """
    tracked = tracked_files(repo)
    git_dir = git_stdout("rev-parse", "--absolute-git-dir", cwd=repo)

    def one(module: str) -> Row | str:
        return record(module, repo, tracked, git_dir)

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        results = list(pool.map(one, queue))
    recorded, refused = [], {}
    for module, result in zip(queue, results, strict=True):
        if isinstance(result, Row):
            table.rows[module] = result
            recorded.append(module)
        else:
            refused[module] = result
            table.rows.pop(module, None)
    return recorded, refused
