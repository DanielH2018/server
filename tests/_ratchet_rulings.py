"""The length of each `DECIDED:` note in a file, for the long-note ratchet.

A note keeps the choice and one reason, in at most `RULING_LINES` lines
(`docs/adr/index.md`, *Writing and citing a marker*). `_ratchet_census.py` counts the longer
ones per file. `marker_at` in `scripts/docs/reference/decisions.py` decides which lines open a
note.
"""

import re

from docs.reference.decisions import marker_at

RULING_LINES = 3

_LEADER = re.compile(r"^\s*(#|//|--|;)")
_BLOCK_CLOSE = {"{#": "#}", "<!--": "-->"}


def _in_note(line: str, leader: str) -> bool:
    if leader:
        found = _LEADER.match(line)
        return bool(found) and found[1] == leader
    return bool(line.strip(' "'))


def ruling_lengths(text: str) -> list[tuple[int, int]]:
    """(line number, length) of each `DECIDED:` note, a marker opening the next note.

    A note in line comments runs to the end of the comment, a bare `#` line included. One that
    opens a block comment, such as Jinja's, runs to the closing mark. One in a docstring runs
    to the end of its paragraph.
    """
    lines = text.splitlines()
    notes = []
    for start, line in enumerate(lines):
        if marker_at(line) == -1:
            continue
        opening = line.lstrip()
        close = next((c for o, c in _BLOCK_CLOSE.items() if opening.startswith(o)), "")
        found = _LEADER.match(line)
        leader = found[1] if found else ""
        end = start + 1
        while end < len(lines) and marker_at(lines[end]) == -1:
            if close:
                if close in lines[end - 1]:
                    break
            elif not _in_note(lines[end], leader):
                break
            end += 1
        notes.append((start + 1, end - start))
    return notes


def long_rulings(text: str) -> int:
    """How many of a file's `DECIDED:` notes run past `RULING_LINES` lines."""
    return sum(length > RULING_LINES for _, length in ruling_lengths(text))
