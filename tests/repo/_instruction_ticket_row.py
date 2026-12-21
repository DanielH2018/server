"""The census row holding instruction files free of parenthesised ticket numbers."""

import re

from _row_table import Census, Subject, tracked
from lib.facts.citations import is_fact_doc

_PROVENANCE = re.compile(r"\((?:#\d{3,}(?:, )?)+\)")


def _ticket_offence(subject: Subject) -> list[str]:
    return [
        f"line {n}: {line.strip()}"
        for n, line in enumerate(subject.text.splitlines(), 1)
        if _PROVENANCE.search(line) and "DECIDED" not in line
    ]


INSTRUCTIONS_CITE_NO_PROVENANCE_TICKET = Census(
    name="instructions-cite-no-provenance-ticket",
    reason=(
        "A ticket number in parentheses after a sentence says who asked for the rule, which "
        "changes nothing a reader does, and every session that loads the file pays for it. "
        "`.claude/rules/facts.md` puts it in the commit message. A ticket the reader must act on "
        "is part of the sentence (`close issue #1234`), and a `DECIDED` line may cite its ruling."
    ),
    files=lambda: [rel for rel in tracked("*.md") if is_fact_doc(rel)],
    offence=_ticket_offence,
    red=(
        Subject("CLAUDE.md", "The page is UI state (#11514). Edit it there.\n"),
        Subject("CLAUDE.md", "The webhook was rotated (#1388, #1389).\n"),
    ),
    green=(
        Subject("CLAUDE.md", "Delete the task in the PR that closes issue #12579.\n"),
        Subject("CLAUDE.md", "- **DECIDED: one skill, not two** (#2428)\n"),
        Subject("CLAUDE.md", "Upstream has it open (Lidarr/Lidarr#6195).\n"),
    ),
    min_matches=100,
    must_find=frozenset({"CLAUDE.md", ".claude/rules/facts.md"}),
)
