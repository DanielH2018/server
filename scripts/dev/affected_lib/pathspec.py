"""Which tracked paths a git command that read the index could have listed.

A test module that runs `git ls-files -- '*.py'` reads git's index, but only a change to a
`.py` path can change what it saw. `record.py` keeps the pathspecs of each such command in
the module's row, and `table.py:select` matches an added or deleted path against them.

The parse is conservative. A command it cannot narrow records `WHOLE_INDEX`, which matches
every path, so the module is selected by any add or delete as if it had no pathspecs:

- only `git ls-files` and `git grep`, with no option before the subcommand;
- started from the repository root;
- only the arguments after `--`, and for `ls-files` no argument before it that is not an
  option, because `ls-files` takes a pathspec there too;
- no pathspec with `:` magic, a `\\` escape, a `[` class or an empty or `.` component,
  which git rewrites or reads as magic.

The matcher follows git's default pathspec rules: a spec matches the path it names and
everything below it, `*` matches any run of characters including `/`, and `?` matches any
one. `test_affected_pathspec_properties.py` holds it against `git ls-files` itself.
"""

import os.path
import re
from collections.abc import Iterable
from functools import cache

from dev.affected_lib.trace import Start

WHOLE_INDEX = "*"
_SUBCOMMANDS = frozenset({"ls-files", "grep"})
_UNSUPPORTED = re.compile(r"[:\\\[]")


def listed_by(starts: Iterable[Start | None], repo: str) -> frozenset[str]:
    """The pathspecs through which the processes `starts` read the index of `repo`.

    Returns:
        No pathspec when `starts` is empty, and `WHOLE_INDEX` alone when any one of them
        could have listed every path.
    """
    specs = frozenset().union(*(_read_by(start, repo) for start in starts))
    return frozenset({WHOLE_INDEX}) if WHOLE_INDEX in specs else specs


def _read_by(start: Start | None, repo: str) -> frozenset[str]:
    whole = frozenset({WHOLE_INDEX})
    if start is None or start.argv is None or start.cwd != repo:
        return whole
    argv = start.argv
    if len(argv) < 2 or os.path.basename(argv[0]) != "git":
        return whole
    if argv[1] not in _SUBCOMMANDS:
        return whole
    try:
        split = argv.index("--")
    except ValueError:
        return whole
    if argv[1] == "ls-files" and any(not arg.startswith("-") for arg in argv[2:split]):
        return whole
    specs = argv[split + 1 :]
    if not specs or any(not _supported(spec) for spec in specs):
        return whole
    return frozenset(specs)


def _supported(spec: str) -> bool:
    return (
        bool(spec)
        and not spec.startswith("/")
        and "//" not in spec
        and not _UNSUPPORTED.search(spec)
        and not {".", ".."} & set(spec.split("/"))
    )


def matches(spec: str, path: str) -> bool:
    """Whether the pathspec `spec`, given from the repository root, matches `path`."""
    if path == spec or path.startswith(spec if spec.endswith("/") else f"{spec}/"):
        return True
    pattern = _wildcard(spec)
    return pattern is not None and pattern.fullmatch(path) is not None


@cache
def _wildcard(spec: str) -> re.Pattern[str] | None:
    if not {"*", "?"} & set(spec):
        return None
    pieces = {"*": ".*", "?": "."}
    return re.compile(
        "".join(pieces.get(char, re.escape(char)) for char in spec), re.DOTALL
    )
