"""The census rows over what an operator runbook lists and leaves behind."""

import re

from _doc_anchors import slug
from _row_table import REPO, Census, Subject, tracked

_BREAK_GLASS = "docs/recovery/break-glass.md"
_LIST = "## Pick your emergency\n"
_SCENARIO = re.compile(r"^### (Scenario: .+)$", re.MULTILINE)
_LISTED = re.compile(r"^1\. \[[^\]]+\]\(#([\w-]+)\): (?:drilled|partly|never)$", re.M)
_FENCED = re.compile(r"^[ \t]*```[^\n]*\n(.*?)^[ \t]*```", re.MULTILINE | re.DOTALL)
_SYSTEMCTL = re.compile(
    r"\bsystemctl (mask|unmask)\b((?: +--[\w-]+)*)((?: +[\w@.-]+)+)"
)


def _unlisted_scenarios(subject: Subject) -> list[str]:
    listed = set(_LISTED.findall(subject.text.partition(_LIST)[2].split("\n## ")[0]))
    scenarios = {slug(h) for h in _SCENARIO.findall(subject.text)}
    return [f"the list lacks #{a}" for a in sorted(scenarios - listed)] + [
        f"the list links #{a}, which no scenario has"
        for a in sorted(listed - scenarios)
    ]


def _units(text: str, verb: str) -> set[str]:
    commands = "\n".join(_FENCED.findall(text)).replace("\\\n", " ")
    return {
        unit
        for line in commands.splitlines()
        for found in _SYSTEMCTL.finditer(line)
        if found[1] == verb
        for unit in found[3].split()
    }


def _left_masked(subject: Subject) -> list[str]:
    masked = _units(subject.text, "mask") - _units(subject.text, "unmask")
    return [f"masks {unit} and never unmasks it" for unit in sorted(masked)]


BREAK_GLASS_LISTS_EVERY_SCENARIO = Census(
    name="break-glass-lists-every-scenario",
    reason=(
        "A reader in an emergency picks a scenario from the list at the top of the page, on a "
        "phone. A scenario the list leaves out is one they scroll past 400 lines of kit to "
        "miss. Add `1. [short words](#anchor): partly` or `: never` under `Pick your "
        "emergency`."
    ),
    files=lambda: [_BREAK_GLASS],
    offence=_unlisted_scenarios,
    red=(
        Subject("a.md", f"{_LIST}\n### Scenario: a thing broke\n"),
        Subject("a.md", f"{_LIST}\n1. [Gone](#scenario-gone): never\n"),
    ),
    green=(
        Subject(
            "a.md",
            f"{_LIST}\n1. [x](#scenario-a-thing-broke): never\n\n"
            "### Scenario: a thing broke\n",
        ),
    ),
)

RUNBOOKS_UNMASK_WHAT_THEY_MASK = Census(
    name="runbooks-unmask-what-they-mask",
    reason=(
        "A unit a runbook masks stays off until something unmasks it, and reconcile never "
        "starts a masked unit. The Ubuntu upgrade steps once left daniel-pi0's weekly reboot "
        "off. Name every masked unit in the `unmask` command too."
    ),
    files=lambda: [
        rel
        for rel in tracked("docs/*.md")
        if not rel.startswith("docs/archive/")
        and _units((REPO / rel).read_text(), "mask")
    ],
    offence=_left_masked,
    red=(
        Subject(
            "a.md",
            "```bash\nsudo systemctl mask --now a.timer \\\n  b.timer\n"
            "sudo systemctl unmask a.timer\n```\n",
        ),
    ),
    green=(
        Subject(
            "a.md",
            "```bash\nsudo systemctl mask --now a.timer\n```\n\n"
            "```bash\nsudo systemctl unmask a.timer\n```\n",
        ),
    ),
    min_matches=3,
    must_find=frozenset({"docs/recovery/upgrades/ubuntu-upgrade.md"}),
)
