#!/usr/bin/env python3
"""Print why a line is there: the note over it as first written, and that commit's message.

A `DECIDED:` note keeps the choice and one reason. Its evidence is in the commit that wrote it,
which `git blame` misses once a later commit moves the file. This searches history for the
note's opening words instead, then lists each later commit that changed the note. Two notes can
open with the same words, so it also searches for the note's whole first line and prints both
commits when they differ.

    uv run python scripts/dev/why.py k8s/roles/zot/builder.py:142

The line may be any line of the note or the code under it. A line with no comment over it is
searched for by its own text. Each search reads the whole history, about 6 seconds.

Exit codes: 0 printed, 1 the line is not in a commit yet, 64 bad arguments.
"""

import re
import sys
from dataclasses import dataclass
from pathlib import Path

from lib.cli_help import ArgumentParser
from lib.exit_codes import USAGE_ERROR
from lib.git import git, git_stdout

MARKER = "DECIDED:"
# Shorter text, such as a lone `]`, is in too many files to name one commit.
SHORTEST = 12
# How many words after the marker name a note. A cut keeps these and often rewraps the rest.
OPENING_WORDS = 4

_LEADER = re.compile(r"^\s*(?:#(?!!)|//|\{#-?|--\s|;)\s?")


@dataclass(frozen=True)
class Note:
    """A run of lines in one file, 0-based and end-exclusive, and the text that opens it."""

    start: int
    end: int
    opening: str


def _bare(line: str) -> str:
    return _LEADER.sub("", line).strip()


def _opening(line: str) -> str:
    """The text to search history for: a marker and the words after it, else the whole line."""
    text = _bare(line)
    if MARKER not in text:
        return text
    words = text[text.index(MARKER) :].split()[: OPENING_WORDS + 1]
    return " ".join(words).rstrip(".,;:")


def note_at(lines: list[str], index: int) -> Note:
    """The comment that holds or sits right above `lines[index]`, else that line alone.

    A comment with several `DECIDED:` markers is one note per marker.
    """
    last = index
    if not _LEADER.match(lines[last]) and last and _LEADER.match(lines[last - 1]):
        last -= 1
    if not _LEADER.match(lines[last]):
        return Note(index, index + 1, _opening(lines[index]))
    start, end = last, last + 1
    if lines[start].lstrip().startswith("{#"):
        while "#}" not in lines[end - 1] and end < len(lines):
            end += 1
        return Note(start, end, _opening(lines[start]))
    while start and _LEADER.match(lines[start - 1]) and MARKER not in lines[start]:
        start -= 1
    while end < len(lines) and _LEADER.match(lines[end]) and MARKER not in lines[end]:
        end += 1
    return Note(start, end, _opening(lines[start]))


def _nearest(lines: list[str], opening: str, index: int) -> int | None:
    """The line of `lines` holding `opening` that is closest to `index`."""
    hits = [n for n, line in enumerate(lines) if opening in line]
    return min(hits, key=lambda n: abs(n - index), default=None)


def _marked(line: str) -> str:
    """The text of `line` from its marker on, or all of it without one."""
    text = _bare(line)
    return text[text.index(MARKER) :] if MARKER in text else text


def _first(root: Path, text: str) -> str | None:
    """The oldest commit that added or removed `text`, or None."""
    found = git_stdout("log", "--reverse", "--format=%H", f"-S{text}", cwd=root)
    return next(iter(found.split()), None)


def _written(
    root: Path, sha: str, text: str, index: int, heading: str
) -> list[str] | None:
    """The note holding `text` as commit `sha` left it, with that commit's message."""
    source = git_stdout(
        "show", "--format=", "--name-only", f"-S{text}", sha, cwd=root
    ).splitlines()[0]
    then = git("show", f"{sha}:{source}", cwd=root).stdout.splitlines()
    at = _nearest(then, text, index)
    if at is None:
        return None
    note = note_at(then, at)
    return [
        f"{heading} {_commit(root, sha)}",
        f"  {source}",
        *(f"  | {row.strip()}" for row in then[note.start : note.end]),
        "",
        git_stdout("log", "-1", "--format=%b", sha, cwd=root),
    ]


def explain(root: Path, path: str, line: int) -> str | None:
    """The report on `path`:`line` (1-based), or None when no commit holds its note.

    Raises:
        ValueError: The line is out of range, or its text is too short to search for.
    """
    lines = (root / path).read_text().splitlines()
    if not 0 < line <= len(lines):
        raise ValueError(f"{path} has {len(lines)} lines")
    note = note_at(lines, line - 1)
    opening, wording = note.opening, _marked(lines[note.start])
    if len(opening) < SHORTEST:
        raise ValueError(f"{path}:{line} is too short to search for: {opening!r}")

    first = _first(root, opening)
    if first is None:
        return None
    worded = _first(root, wording) if wording != opening else first
    older = "First written in"
    report = []
    if worded and worded != first:
        report = _written(root, worded, wording, line - 1, "This wording is from") or []
        report.append("")
        older = "Oldest note that opens the same way; it may be another ruling:"
    oldest = _written(root, first, opening, line - 1, older)
    if oldest is None:
        return None
    report += oldest
    later = [sha for sha in _edits(root, path, opening, line - 1) if sha != first]
    if later:
        report += ["", "Changed since (`git show <sha>` prints one):"]
        report += ["  " + _commit(root, sha) for sha in later]
    return "\n".join(report)


def _commit(root: Path, sha: str) -> str:
    return git_stdout("log", "-1", "--format=%h %as %s", sha, cwd=root)


def _edits(root: Path, path: str, opening: str, index: int) -> list[str]:
    """The commits that changed the note or the line under it, oldest first.

    The line under it is in the range because git reports lines cut from the end of a range
    only when the range reaches past them.
    """
    held = git("show", f"HEAD:{path}", cwd=root, check=False)
    lines = held.stdout.splitlines()
    at = _nearest(lines, opening, index)
    if held.returncode or at is None:
        return []
    note = note_at(lines, at)
    span = f"-L{note.start + 1},{min(note.end + 1, len(lines))}:{path}"
    return git_stdout("log", "--reverse", "-s", "--format=%H", span, cwd=root).split()


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("where", metavar="FILE:LINE")
    args = parser.parse_args(argv)
    name, _, number = args.where.rpartition(":")
    if not number.isdigit() or not Path(name).is_file():
        parser.error(f"{args.where} is not FILE:LINE for a file that exists")
    file = Path(name).resolve()
    root = Path(git_stdout("rev-parse", "--show-toplevel", cwd=file.parent))
    try:
        report = explain(root, file.relative_to(root).as_posix(), int(number))
    except ValueError as err:
        print(f"why.py: error: {err}", file=sys.stderr)
        return USAGE_ERROR
    if report is None:
        print(f"why.py: no commit holds the note at {args.where} yet", file=sys.stderr)
        return 1
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
