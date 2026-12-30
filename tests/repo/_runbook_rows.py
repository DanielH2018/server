"""The census rows over what an operator runbook leaves behind."""

import re

from _row_table import REPO, Census, Subject, tracked

_FENCED = re.compile(r"^[ \t]*```[^\n]*\n(.*?)^[ \t]*```", re.MULTILINE | re.DOTALL)
_SYSTEMCTL = re.compile(
    r"\bsystemctl (mask|unmask)\b((?: +--[\w-]+)*)((?: +[\w@.-]+)+)"
)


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
