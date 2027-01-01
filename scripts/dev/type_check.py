#!/usr/bin/env python3
"""Type-check the Python a change can affect, with pyright.

    uv run python scripts/dev/type_check.py --commit               # the files a commit changes
    uv run python scripts/dev/type_check.py --since origin/master  # what a branch can affect
    uv run python scripts/dev/type_check.py                        # the whole project
    uv run python scripts/dev/type_check.py some/file.py           # those files alone

Pyright's verdict on a file depends on the file, on every module it imports in turn, and on
the configuration. So a change to a project that was clean can add an error only in a changed
file or in one that imports a changed file, directly or through others, and `--since` checks
exactly those. `affected` finds them by module name in every directory an import can resolve
in, so it can name a file the change does not reach and never leaves out one it does.

`--commit` leaves the importers and the configuration to the `--since origin/master` run that
`repo_guards.py` makes before a pull request, because a shared module reaches most of the project.

The whole project is checked when the diff is empty, as in CI's clean checkout. `--since` also
checks it when the diff changes the configuration or reaches more than half of the files.

A whole-project run holds about 3 GiB, so it waits for a test slot (`lib/run_slots.py`). A run
over `SLOT_FREE_FILES` files or fewer stays under 1 GiB and takes none.

Exit codes: pyright's own, and 64 for bad arguments.
"""

import contextlib
import re
import subprocess
import sys
import tomllib
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path, PurePosixPath

from lib import run_slots
from lib.cli_help import ArgumentParser
from lib.exit_codes import OK
from lib.git import git_stdout
from lib.repo_paths import REPO

# Either one decides the verdict on every file.
CONFIGURATION = frozenset({"pyproject.toml", "uv.lock"})
SUFFIXES = (".py", ".pyi")
# 293 files hold 0.9 GiB.
SLOT_FREE_FILES = 300

# Read by pattern, because parsing the tree takes longer than most of the checks it selects.
# A match inside a string only adds a file.
_IMPORT = re.compile(
    r"(?:^|[;:])[ \t]*(?:"
    r"from[ \t]+(?P<module>[.\w]+)[ \t]+import[ \t]*"
    r"(?P<names>\((?:[^)#]|\#[^\n]*)*\)|(?:[^\n\\]|\\\n)*)"
    r"|import[ \t]+(?P<modules>(?:[^\n\\]|\\\n)*))",
    re.MULTILINE,
)
_NAME = re.compile(r"([\w.]+)(?:\s+as\s+\w+)?")


def imported_names(source: str) -> set[str]:
    """Every dotted name `source` can import a module by, a relative one with its dots.

    `from a.b import c` gives `a`, `a.b` and `a.b.c`, because `c` can be a module.
    """
    names: set[str] = set()
    for found in _IMPORT.finditer(source):
        module = found["module"] or ""
        stem = module.lstrip(".")
        dots = module[: len(module) - len(stem)]
        body = re.sub(r"#[^\n]*", "", found["names"] or found["modules"] or "")
        for name in ["", *_NAME.findall(body)]:
            parts = [part for part in f"{stem}.{name}".split(".") if part]
            names |= {dots + ".".join(parts[:end]) for end in range(len(parts) + 1)}
    return names - {""}


def importers(
    sources: Mapping[str, str], targets: Iterable[str], roots: Iterable[str]
) -> dict[str, set[str]]:
    """The files of `sources` that can import each of `targets`, by target.

    Args:
        sources: Python files by path, relative to the repository.
        targets: The modules to find importers of, by path; one need not exist.
        roots: The directories an absolute import resolves in, `""` for the repository.
    """
    files_at: dict[str, set[str]] = defaultdict(set)
    for path in targets:
        files_at[path.rpartition(".")[0].removesuffix("/__init__")].add(path)
    found: dict[str, set[str]] = defaultdict(set)
    for path, source in sources.items():
        directory = path.split("/")[:-1]
        above = ["/".join(directory[:end]) for end in range(len(directory), -1, -1)]
        # Pyright tries an absolute import beside the file, then in each directory above it.
        searched = {f"{base}/" if base else "" for base in [*above, *roots]}
        for name in imported_names(source):
            stem = name.lstrip(".")
            tail = stem.replace(".", "/")
            if dots := len(name) - len(stem):
                base = above[min(dots, len(above)) - 1]
                places = [f"{base}/{tail}".strip("/")]
            else:
                places = [prefix + tail for prefix in searched]
            for place in places:
                for target in files_at.get(place, ()):
                    found[target].add(path)
    return found


def affected(
    changed: Collection[str], sources: Mapping[str, str], roots: Iterable[str]
) -> set[str]:
    """The files of `sources` whose verdict a change to `changed` can move.

    Args:
        changed: The added, edited and deleted paths, relative to the repository.
        sources: Every Python file of the project after the change, by path.
        roots: As in `importers`.
    """
    modules = {*sources, *(path for path in changed if path.endswith(SUFFIXES))}
    imported_by = importers(sources, modules, roots)
    reached: set[str] = set()
    todo = list(changed)
    while todo:
        if (path := todo.pop()) not in reached:
            reached.add(path)
            todo += imported_by.get(path, ())
    return reached & sources.keys()


def project(repo: Path = REPO) -> tuple[dict[str, str], set[str]]:
    """The tracked Python files `[tool.pyright]` includes, with their text, and its import roots."""
    config = tomllib.loads((repo / "pyproject.toml").read_text())["tool"]["pyright"]
    excluded = {entry for entry in config["exclude"] if "*" not in entry}
    listed = git_stdout("ls-files", "--", *config["include"], cwd=repo).splitlines()
    sources = {
        path: (repo / path).read_text()
        for path in listed
        if path.endswith(SUFFIXES)
        and (repo / path).is_file()
        and not excluded & {path, *map(str, PurePosixPath(path).parents)}
    }
    roots = {"", *config["extraPaths"]}
    for environment in config.get("executionEnvironments", []):
        roots |= {environment["root"], *environment.get("extraPaths", [])}
    return sources, roots


def selection(
    since: str, repo: Path = REPO, *, importers_too: bool = True
) -> list[str] | None:
    """The files to check for the change from `since` to the working tree, or None for all."""
    changed = git_stdout("diff", "--name-only", "--no-renames", since, cwd=repo)
    paths = set(changed.splitlines())
    if not paths:
        return None
    if not importers_too:
        return sorted(paths & project(repo)[0].keys())
    if paths & CONFIGURATION:
        return None
    sources, roots = project(repo)
    found = affected(paths, sources, roots)
    return None if len(found) > len(sources) / 2 else sorted(found)


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(
        description=__doc__, example="scripts/dev/type_check.py --since origin/master"
    )
    parser.add_argument(
        "--since",
        metavar="REF",
        help="check the files the change from REF to the working tree can affect",
    )
    parser.add_argument(
        "--commit",
        action="store_true",
        help="check the files that differ from HEAD, without the files that import them",
    )
    parser.add_argument(
        "files", nargs="*", help="check these files alone, whatever the options say"
    )
    args = parser.parse_args(argv)
    files = args.files or None
    if not files and args.commit:
        files = selection("HEAD", importers_too=False)
    elif not files and args.since:
        files = selection(args.since)
    if files == []:
        print("no Python file to type-check")
        return OK
    if files is not None:
        print(f"type-checking {len(files)} files", flush=True)
    heavy = files is None or len(files) > SLOT_FREE_FILES
    with run_slots.hold() if heavy else contextlib.nullcontext():
        return subprocess.run(
            [sys.executable, "-m", "pyright", *(files or [])], cwd=REPO, check=False
        ).returncode


if __name__ == "__main__":
    sys.exit(main())
