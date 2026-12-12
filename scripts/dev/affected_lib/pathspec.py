"""Which tracked paths a git command that read the index could have listed.

A test module that runs `git ls-files -- '*.py'` reads git's index, but only a change to a
`.py` path can change what it saw. `record.py` keeps the pathspecs of each such command in
the module's row, and `table.py:select` matches an added or deleted path against them.

The parse is conservative. A command it cannot narrow records `WHOLE_INDEX`, which matches
every path, so the module is selected by any add or delete as if it had no pathspecs:

- only `git ls-files`, `git grep`, `git diff` and `git log`, with no option before the
  subcommand but `-C` with an absolute directory;
- started, after any `-C`, at the repository root or a directory below it, whose path then
  prefixes each relative pathspec; an absolute pathspec under the root loses the root;
- for `grep`, `diff` and `log`, only the arguments after `--`, because a pattern or a
  revision can stand before it. A `diff` or `log` with `--no-index`, `--full-diff` or
  `--follow` before it reads past its pathspecs;
- for `ls-files`, the arguments after `--` and the non-options before it, provided every
  option before it is one of `_LS_FILES_FLAGS`, which take no value;
- no pathspec with `:` magic, a `\\` escape, a `[` class or an empty or `.` component,
  which git rewrites or reads as magic. An exclude (`:!`, `:^`, `:(exclude)`) is the one
  magic kept, and it is dropped: leaving it out can only widen what the command listed;
- a command with no pathspec left lists the directory it started in, but a `diff` or `log`
  lists the whole tree.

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
_LIST_FROM_CWD = frozenset({"ls-files", "grep"})
_LIST_FROM_ROOT = frozenset({"diff", "log"})
_SUBCOMMANDS = _LIST_FROM_CWD | _LIST_FROM_ROOT
_PAST_PATHSPECS = frozenset({"--no-index", "--full-diff", "--follow"})
_LS_FILES_FLAGS = frozenset(
    {"-z", "-s", "--stage", "-c", "--cached", "--full-name", "--error-unmatch"}
)
_EXCLUDES = (":!", ":^", ":(exclude)")
_UNSUPPORTED = re.compile(r"[:\\\[]")
_LITERAL = re.compile(r"[:\\\[*?]")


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
    if start is None or start.argv is None:
        return whole
    argv = start.argv
    if not argv or os.path.basename(argv[0]) != "git":
        return whole
    cwd, rest = start.cwd, list(argv[1:])
    while len(rest) > 1 and rest[0] == "-C" and rest[1].startswith("/"):
        cwd, rest = os.path.normpath(rest[1]), rest[2:]
    if not rest or rest[0] not in _SUBCOMMANDS:
        return whole
    prefix = _prefix(cwd, repo)
    specs = _pathspecs(rest[0], rest[1:])
    if prefix is None or specs is None:
        return whole
    rooted = []
    for spec in specs:
        if spec.startswith("/"):
            spec = spec[len(repo) + 1 :] if spec.startswith(f"{repo}/") else ""
        elif prefix:
            spec = prefix + spec
        if not _supported(spec):
            return whole
        rooted.append(spec)
    if rooted:
        return frozenset(rooted)
    return frozenset({prefix}) if prefix and rest[0] in _LIST_FROM_CWD else whole


def _prefix(cwd: str, repo: str) -> str | None:
    """The path of `cwd` below `repo` with a trailing `/`, `""` at the root, None elsewhere."""
    if cwd == repo:
        return ""
    below = cwd[len(repo) + 1 :] if cwd.startswith(f"{repo}/") else ""
    return f"{below}/" if below and not _LITERAL.search(below) else None


def _pathspecs(subcommand: str, args: list[str]) -> list[str] | None:
    """The positive pathspecs `git <subcommand> <args>` names, or None when unsure."""
    split = args.index("--") if "--" in args else len(args)
    before, after = args[:split], args[split + 1 :]
    if subcommand != "ls-files":
        if split == len(args) or _PAST_PATHSPECS & set(before):
            return None
        before = []
    specs = []
    for arg in before:
        if arg.startswith("-"):
            if arg not in _LS_FILES_FLAGS:
                return None
        else:
            specs.append(arg)
    return [spec for spec in specs + after if not spec.startswith(_EXCLUDES)]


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
