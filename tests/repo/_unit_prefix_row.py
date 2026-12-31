"""The row that keeps a renamed unit's old name out of the docs, for `test_census_rows_text.py`."""

import functools
import re

from _host_package_units import KEPT_NAMES, host_package_units
from _row_table import Census, Subject, tracked
from lib.facts.citations import is_fact_doc, is_live_doc

# A service or timer name, with its instance if it has one. A `.j2` tail is a source file.
_UNIT = re.compile(
    r"(?<![\w@.-])([A-Za-z0-9_][A-Za-z0-9_.-]*?)(@[\w%-]*)?\.(service|timer)(?![\w-]|\.j2)"
)


@functools.cache
def _shipped() -> frozenset[str]:
    return KEPT_NAMES | {unit.rel for unit in host_package_units()}


def _offence(subject: Subject) -> list[str]:
    found = []
    for n, line in enumerate(subject.text.splitlines(), 1):
        for base, instance, suffix in _UNIT.findall(line):
            name = f"{base}{'@' if instance else ''}.{suffix}"
            if name not in _shipped() and f"homelab-{name}" in _shipped():
                found.append(f"line {n}: `{name}` ships as `homelab-{name}`")
    return found


DOCS_NAME_UNITS_AS_THEY_SHIP = Census(
    name="docs-name-units-as-they-ship",
    reason=(
        "The host packages ship their units as `homelab-<name>`, and no alias keeps the old "
        "name. A unit name without the prefix, copied from a page into `systemctl` or "
        "`journalctl`, names no unit. Write the name the package ships."
    ),
    files=lambda: [
        rel for rel in tracked("*.md") if is_live_doc(rel) or is_fact_doc(rel)
    ],
    offence=_offence,
    red=(
        Subject("docs/a.md", "`claude-rc.service` runs as `sys_user`."),
        Subject("docs/a.md", "The weekly claude-rc-restart.timer restarts it."),
        Subject("docs/a.md", "Read `journalctl -u claude-land@123.service`."),
    ),
    green=(
        Subject("docs/a.md", "`homelab-claude-rc.service` runs as `sys_user`."),
        Subject("docs/a.md", "`claude-triage@.service` keeps its name."),
        Subject("docs/a.md", "`k3s.service` comes from k3s, not from a package."),
        Subject("docs/a.md", "Its source is `templates/claude-rc.service.j2`."),
    ),
    min_matches=80,
    must_find=frozenset({"docs/claude/claude-tooling.md", "CLAUDE.md"}),
)
