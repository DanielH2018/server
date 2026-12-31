"""The census row holding a listed check's schedule and deadline to its `checks:` entry."""

import re
from pathlib import PurePosixPath

from _helpers import REPO
from _row_table import Census, Subject, tracked
from lib import yaml_fast
from lib.json_types import as_object

_COMPONENTS = PurePosixPath("hosts/components")
_DEADLINE = re.compile(
    r"\b(?:DEADLINE_S|deadline_s)[\"']?\s*[=:]\s*\d+"
    r"|--deadline-s[ =]\d+"
    r"|write_check_textfile .*\)\"? \d+"
)
_SCHEDULE = re.compile(
    r"^(?:OnCalendar|OnUnitActiveSec)=(?!\{\{ checks\[).+", re.MULTILINE
)


def _listed_timers(rel: str) -> set[str]:
    """The timers the `checks:` of `rel`'s component name, empty for a file of no component."""
    path = PurePosixPath(rel)
    if not path.is_relative_to(_COMPONENTS):
        return set()
    spec = REPO / _COMPONENTS / path.relative_to(_COMPONENTS).parts[0] / "component.yml"
    if not spec.is_file():
        return set()
    component: dict = as_object(yaml_fast.safe_load(spec.read_text()) or {}, str(spec))
    return {check["timer"] for check in (component.get("checks") or {}).values()}


def _schedule_literals(subject: Subject) -> list[str]:
    name = PurePosixPath(subject.rel).name.removesuffix(".j2")
    timers = _listed_timers(subject.rel) if name.endswith(".timer") else set()
    # A unit template may ship under the `homelab-` name its component.yml gives it.
    if {name, f"homelab-{name}"} & timers:
        return _SCHEDULE.findall(subject.text)
    return []


def _literals(subject: Subject) -> list[str]:
    return _DEADLINE.findall(subject.text) + _schedule_literals(subject)


_AIDE = "hosts/components/aide-scan"

A_CHECKS_SCHEDULE_LIVES_IN_ITS_ENTRY = Census(
    name="a-checks-schedule-lives-in-its-entry",
    reason=(
        "A listed check's schedule and deadline are written once, in its entry under "
        "`checks:` in component.yml. A number typed in a timer, a unit or a script is a second "
        'copy to keep in step. A timer reads `checks["<check>"].on_calendar` or `.every`, and a '
        "producer reads its deadline from the installed list through the check library."
    ),
    files=lambda: [
        rel
        for rel in tracked("hosts/*")
        if "/tests/" not in rel and not rel.endswith((".md", "/component.yml"))
    ],
    offence=_literals,
    red=(
        Subject(f"{_AIDE}/templates/aide-check.sh.j2", "DEADLINE_S=626400\n"),
        Subject("hosts/lib/checkout_sync.py", "DEADLINE_S = 7200\n"),
        Subject(f"{_AIDE}/units/x.service.j2", "ExecStart=/x --deadline-s 14400\n"),
        Subject(
            f"{_AIDE}/units/x.service.j2",
            """ExecStopPost=/bin/bash -c 'write_check_textfile x 1 "$(date +%%s)" 700'\n""",
        ),
        Subject(
            f"{_AIDE}/units/homelab-aide-check.timer.j2",
            "OnCalendar=Mon *-*-* 03:00:00\n",
        ),
        Subject(
            "hosts/components/claude-code/templates/claude-clone-sync.timer.j2",
            "OnUnitActiveSec=15min\n",
        ),
    ),
    green=(
        Subject(
            f"{_AIDE}/templates/aide-check.sh.j2",
            'DEADLINE_S={{ checks["aide-check"].deadline_s }}\n',
        ),
        Subject(
            f"{_AIDE}/units/homelab-aide-check.timer.j2",
            'OnCalendar={{ checks["aide-check"].on_calendar }}\nPersistent=true\n',
        ),
        # A timer that runs no listed check keeps its schedule in its file.
        Subject(
            "hosts/components/builder/units/homelab-builder.timer",
            "OnUnitActiveSec=1min\n",
        ),
    ),
    must_find=frozenset(
        {
            "hosts/lib/checkout_sync.py",
            f"{_AIDE}/templates/aide-check.sh.j2",
            f"{_AIDE}/units/homelab-aide-check.timer.j2",
        }
    ),
)
