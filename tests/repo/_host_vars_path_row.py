"""The census row holding instruction files and live docs free of `host_vars/` paths."""

import re

from _row_table import Census, Subject, tracked
from lib.facts.citations import GENERATED_BLOCK, is_fact_doc, is_live_doc, mask_history

_HOST_VARS_PATH = re.compile(r"(?<![\w./-])host_vars/")


def _host_vars_offence(subject: Subject) -> list[str]:
    prose = mask_history(GENERATED_BLOCK.sub("", subject.text))
    return [
        f"line {n}: {line.strip()}"
        for n, line in enumerate(prose.splitlines(), 1)
        if _HOST_VARS_PATH.search(line)
    ]


INSTRUCTIONS_NAME_NO_HOST_VARS_PATH = Census(
    name="instructions-name-no-host-vars-path",
    reason=(
        "A host's variables live in `hosts/<host>/vars.yml`; no `host_vars/` directory has "
        "existed since the host packages replaced Ansible. A doc that names "
        "`host_vars/daniel-pi.yml` sends a session to edit or read a file that is not there, "
        "and the facts lint cannot see it, because an untracked path is prose to the lint. "
        "Instruction files are in scope as well as live docs: a skill, a reviewer "
        "agent and a component doc each carried one. Name `hosts/<host>/vars.yml`, or open "
        "a paragraph that records the past with `**HISTORY —`."
    ),
    files=lambda: [
        rel for rel in tracked("*.md") if is_live_doc(rel) or is_fact_doc(rel)
    ],
    offence=_host_vars_offence,
    red=(
        Subject("docs/a.md", "Add it to `host_vars/daniel-pi.yml`.\n"),
        Subject(
            ".claude/skills/x/SKILL.md", "The mode is in host_vars/daniel-box.yml.\n"
        ),
    ),
    green=(
        Subject("docs/a.md", "Add it to `hosts/daniel-pi/vars.yml`.\n"),
        Subject("docs/a.md", "**HISTORY — it lived in `host_vars/daniel-pi.yml`.**\n"),
        Subject("docs/a.md", "The reader is `Estate.host_vars`, a mapping.\n"),
    ),
    min_matches=200,
    must_find=frozenset(
        {
            ".claude/skills/land-after-merge/SKILL.md",
            "hosts/components/mkv-attachment-repair/CLAUDE.md",
        }
    ),
)
