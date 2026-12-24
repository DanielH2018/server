"""Which tracked paths a git command that read the index or a revision could have reached.

A test module that runs `git ls-files -- '*.py'` reads git's index, but only a change to a
`.py` path can change what it saw. `record.py` keeps the pathspecs of each such command in
the module's row, and `table.py:select` matches an added or deleted path against them.
`listed_by` reads those commands.

A module that runs `git show HEAD:<path>` depends on the content of `<path>`, which git takes
from its object store. `read_at_revision` names what such a command could have read, and
`record.py` records each tracked path that matches as a file the module read.

The parse is conservative. A command it cannot narrow records `WHOLE_INDEX`, which matches
every path, so the module is selected by any add or delete as if it had no pathspecs, and by
any change at all when the command read a revision:

- only `git ls-files`, `git grep`, `git diff`, `git log`, `git archive` and `git ls-tree`,
  with no option before the subcommand but `-C` with an absolute directory, `-c` and
  `_GLOBAL_FLAGS`;
- started, after any `-C`, at the repository root or a directory below it, whose path then
  prefixes each relative pathspec; an absolute pathspec under the root loses the root;
- for `grep`, `diff`, `log` and `archive`, only the arguments after `--`, because a pattern
  or a revision can stand before it. A `diff` or `log` with `--no-index`, `--full-diff` or
  `--follow` before it reads past its pathspecs;
- for `ls-files` and `ls-tree`, the arguments after `--` and the non-options before it,
  provided every option before it is one of `_FLAGS`, which take no value. The first
  argument of `ls-tree` is its revision;
- no pathspec with `:` magic, a `\\` escape, a `[` class or an empty or `.` component,
  which git rewrites or reads as magic. An exclude (`:!`, `:^`, `:(exclude)`) is kept, and
  the same rules hold for the path it names. A `:(glob)` is kept as the plain pathspec that
  matches everything it does and more;
- a command with no positive pathspec lists the directory it started in, but a `diff` or
  `log` lists the whole tree.

Each positive pathspec is recorded as a `Spec` that carries every exclude of its command, so
`git grep -l x -- ':!*tests/*'` at the root records the root less `*tests/*`. One command's
excludes never reach another command's specs: a path the other command listed stays listed.

Three more rules are for a command that read a revision:

- `git show` and `git cat-file` name what they read as `<revision>:<path>`, from the
  repository root. `git cat-file --batch` takes the names on stdin, so it records the root.
- A subcommand in `_NO_CONTENT` records nothing. `git diff` and `git log` are among them:
  every commit changes the history they read, so a row that held it would select the module
  on every pull request.
- An object named by its id alone, as in `git cat-file -p <id>`, records nothing.

The matcher follows git's default pathspec rules: a spec matches the path it names and
everything below it, `*` matches any run of characters including `/`, and `?` matches any
one. `test_affected_pathspec_properties.py` holds it against `git ls-files` itself.
"""

import os.path
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache

from dev.affected_lib.trace import Start
from lib.git import is_plain_pathspec


@dataclass(frozen=True, order=True)
class Spec:
    """One positive pathspec, from the repository root, less its command's excludes.

    Attributes:
        include: The positive pathspec; `""` names the repository root.
        exclude: The pathspecs of every exclude the command gave, sorted.
    """

    include: str
    exclude: tuple[str, ...] = ()

    def matches(self, path: str) -> bool:
        """Whether the command this spec came from could have listed `path`."""
        return _matches(self.include, path) and not any(
            _matches(spec, path) for spec in self.exclude
        )


WHOLE_INDEX = Spec("")
_WHOLE = frozenset({WHOLE_INDEX})
_LIST_FROM_CWD = frozenset({"ls-files", "grep", "archive", "ls-tree"})
_LIST_FROM_ROOT = frozenset({"diff", "log"})
_SUBCOMMANDS = _LIST_FROM_CWD | _LIST_FROM_ROOT
_PAST_PATHSPECS = frozenset({"--no-index", "--full-diff", "--follow"})
_FLAGS = {
    "ls-files": frozenset(
        {"-z", "-s", "--stage", "-c", "--cached", "--full-name", "--error-unmatch"}
    ),
    "ls-tree": frozenset({"-z", "-r", "-t", "-d", "-l", "--name-only", "--full-name"}),
}
_NAMES_OBJECTS = frozenset({"show", "cat-file"})
_NO_CONTENT = frozenset(
    {
        "branch", "check-ignore", "clone", "config", "diff", "fetch", "for-each-ref", "log",
        "ls-files", "ls-remote", "merge-base", "remote", "rev-list", "rev-parse", "status",
        "symbolic-ref", "verify-tag",
    }
)  # fmt: skip
_GLOBAL_FLAGS = frozenset({"--no-optional-locks", "--no-pager"})
_GLOB = ":(glob)"
_LONG_EXCLUDE = ":(exclude)"
_SHORT_EXCLUDES = (":!", ":^")
# Further short magic after `:!` or `:^`: another exclude sign, or `/` for the root.
_SHORT_MAGIC = ("!", "^", "/")
_LITERAL = re.compile(r"[:\\\[*?]")


def listed_by(starts: Iterable[Start | None], repo: str) -> frozenset[Spec]:
    """The pathspecs through which the processes `starts` read the index of `repo`.

    Returns:
        No pathspec when `starts` is empty, and `WHOLE_INDEX` alone when any one of them
        could have listed every path.
    """
    return collapsed(
        frozenset().union(*(_specs(_command(start), repo) for start in starts))
    )


def read_at_revision(starts: Iterable[Start | None], repo: str) -> frozenset[Spec]:
    """The pathspecs whose content the processes `starts` could have read at a revision of `repo`.

    Args:
        starts: How each process that opened the `HEAD` of `repo` was started. One that is
            not git read no content through it.
        repo: The absolute path of the checkout.

    Returns:
        No pathspec when no process read a revision, and `WHOLE_INDEX` alone when any one of
        them could have read every path.
    """
    return collapsed(
        frozenset().union(*(_content_specs(start, repo) for start in starts))
    )


def collapsed(specs: frozenset[Spec]) -> frozenset[Spec]:
    """`specs`, or `WHOLE_INDEX` alone when they hold it."""
    return _WHOLE if WHOLE_INDEX in specs else specs


@dataclass(frozen=True)
class _Command:
    """One git command: the directory it ran in, its subcommand and that one's arguments."""

    cwd: str
    subcommand: str
    args: list[str]


def _command(start: Start | None) -> _Command | None:
    """The git command `start` ran, or None when it is not one the parse can read."""
    if start is None or not start.argv or not _is_git(start.argv):
        return None
    cwd, rest = start.cwd, list(start.argv[1:])
    while len(rest) > 1:
        if rest[0] in _GLOBAL_FLAGS:
            rest = rest[1:]
        elif rest[0] == "-c":
            rest = rest[2:]
        elif rest[0] == "-C" and rest[1].startswith("/"):
            cwd, rest = os.path.normpath(rest[1]), rest[2:]
        else:
            break
    return _Command(cwd, rest[0], rest[1:]) if rest else None


def _is_git(argv: tuple[str, ...]) -> bool:
    return os.path.basename(argv[0]) == "git"


def _content_specs(start: Start | None, repo: str) -> frozenset[Spec]:
    if start is None or (start.argv is not None and not _is_git(start.argv)):
        return frozenset()
    command = _command(start)
    if command is None:
        return _WHOLE
    # `git worktree add` checks files out, so `_NO_CONTENT` cannot hold `worktree`.
    lists_worktrees = command.subcommand == "worktree" and command.args[:1] == ["list"]
    if command.subcommand in _NO_CONTENT or lists_worktrees:
        return frozenset()
    if command.subcommand not in _NAMES_OBJECTS:
        return _specs(command, repo)
    if any(arg.startswith("--batch") for arg in command.args):
        return _WHOLE
    paths = [
        arg.partition(":")[2]
        for arg in command.args
        if ":" in arg and not arg.startswith("-")
    ]
    return frozenset(map(Spec, paths)) if all(map(is_plain_pathspec, paths)) else _WHOLE


def _specs(command: _Command | None, repo: str) -> frozenset[Spec]:
    if command is None or command.subcommand not in _SUBCOMMANDS:
        return _WHOLE
    prefix = _prefix(command.cwd, repo)
    specs = _pathspecs(command.subcommand, command.args)
    if prefix is None or specs is None:
        return _WHOLE
    included, excluded = (_rooted(group, prefix, repo) for group in specs)
    if included is None or excluded is None:
        return _WHOLE
    if not included:
        included = [prefix if command.subcommand in _LIST_FROM_CWD else ""]
    exclude = tuple(sorted(set(excluded)))
    return frozenset(Spec(spec, exclude) for spec in included)


def _prefix(cwd: str, repo: str) -> str | None:
    """The path of `cwd` below `repo` with a trailing `/`, `""` at the root, None elsewhere."""
    if cwd == repo:
        return ""
    below = cwd[len(repo) + 1 :] if cwd.startswith(f"{repo}/") else ""
    return f"{below}/" if below and not _LITERAL.search(below) else None


def _pathspecs(subcommand: str, args: list[str]) -> tuple[list[str], list[str]] | None:
    """The positive and the exclude pathspecs `git <subcommand> <args>` names, or None when unsure.

    An exclude comes back as the pathspec it names, without its magic.
    """
    split = args.index("--") if "--" in args else len(args)
    before, after = args[:split], args[split + 1 :]
    flags = _FLAGS.get(subcommand)
    if flags is None:
        if split == len(args) or _PAST_PATHSPECS & set(before):
            return None
        before, flags = [], frozenset()
    specs = []
    for arg in before:
        if arg.startswith("-"):
            if arg not in flags:
                return None
        else:
            specs.append(arg)
    if subcommand == "ls-tree":
        # `<revision>:<directory>` lists paths relative to that directory.
        if not specs or ":" in specs[0]:
            return None
        specs = specs[1:]
    included, excluded = [], []
    for spec in specs + after:
        if spec.startswith(_LONG_EXCLUDE):
            excluded.append(spec.removeprefix(_LONG_EXCLUDE))
        elif spec.startswith(_SHORT_EXCLUDES):
            if spec[2:].startswith(_SHORT_MAGIC):
                return None
            excluded.append(spec[2:])
        elif spec.startswith(_GLOB):
            glob = spec.removeprefix(_GLOB)
            # Replacing `**/` would hide a `..` after it from the check in `_rooted`.
            if not is_plain_pathspec(glob):
                return None
            # A plain `*` crosses `/` and matches nothing too, so it covers `**/`.
            included.append(glob.replace("**/", "*"))
        else:
            included.append(spec)
    return included, excluded


def _rooted(specs: list[str], prefix: str, repo: str) -> list[str] | None:
    """`specs`, given in the directory `prefix` names, from the repository root; None when unsure."""
    rooted = []
    for spec in specs:
        if spec.startswith("/"):
            spec = spec[len(repo) + 1 :] if spec.startswith(f"{repo}/") else ""
        elif prefix:
            spec = prefix + spec
        if not is_plain_pathspec(spec):
            return None
        rooted.append(spec)
    return rooted


def _matches(spec: str, path: str) -> bool:
    """Whether the pathspec `spec`, given from the repository root, matches `path`."""
    if path == spec or path.startswith(
        spec if not spec or spec.endswith("/") else f"{spec}/"
    ):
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
