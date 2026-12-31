"""The list of checks a host package installs, which Prometheus reads as what should report.

A `component.yml` names each check its timers run::

    checks:
      disk-health:
        timer: homelab-disk-health.timer
        on_calendar: "*:00/10"
        severity: critical
        about: Watches the root disk. Down means its use is over the threshold or df failed.
      systemd-units:
        timer: homelab-systemd-units.timer
        on_calendar: "*:0/5"
        own_rule: SystemdUnitsFailed
        about: Counts the host's failed systemd units.

`timer` is a key of the component's own `enable:` map. A check is expected on a host exactly when
the host's package enables that timer, so an entry carries no `when:`. `severity` is `warning`
unless it says `critical`. `own_rule` names the alert that judges the check's verdict in place of
`CheckFailed`; `CheckNotReporting` still covers the check. `about` is one line of at most
`ABOUT_CAP` characters that both alerts print: what the check does, and what a down verdict means.

The entry is the one place a check's schedule and deadline are written. `on_calendar` is the
timer's `OnCalendar=`, and `every`, an `<N>min` span, is the `OnUnitActiveSec=` of a timer that
counts from its last run. `deadline_s` is the longest legitimate gap between two verdicts. Leave
it out where the schedule repeats every N minutes and one missed run is what the check may lose:
it is then two periods plus 300 seconds. Any other schedule needs it written. When two entries
name one timer, one of them holds the schedule, and the other reads it. The other also reads the
deadline, unless it writes a `deadline_s` of its own, as a check does that a run may leave
unwritten.

The component's templates read `checks["<check>"].on_calendar`, `.every` and `.deadline_s`. A
component that borrows another through `component:` also has each of its checks whose timer it
enables. A timer the component's `files:` does not ship is written here, with the schedule and
nothing else; a timer with a setting of its own, such as `Persistent=`, keeps its file, and the
render refuses a shipped file that holds no such setting.

The deadline is then read back from the producer: the timer's service, and the packaged files
that service names. The render fails when they do not name the check, or when what the timer or
the producer holds is not what the entry says.

The list ships as a static textfile. It never comes from the result files, because a missing
result file would then remove its own expectation. `about` and the timer's unit travel on a
second series, because a label of the first becomes a label of the alert.
"""

import dataclasses
import re
from collections.abc import Mapping
from pathlib import Path

from renderer.renderer_lib.cluster import RenderRefused
from renderer.renderer_lib.host_manifest import UNIT_DIR
from renderer.renderer_lib.host_package import Check, Package

CHECK_LIST = "/var/lib/node-exporter-textfile/homelab-expected-checks.prom"
SERIES = "homelab_check_expected_deadline_seconds"
INFO = "homelab_check_info"
SEVERITIES = ("warning", "critical")
# What the two alerts' descriptions leave for it under their own cap.
ABOUT_CAP = 150

_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
_ALERT = re.compile(r"[A-Z][A-Za-z0-9]*")
_PATH = re.compile(r"/[\w./@-]+")
_ABOUT = re.compile(rf'[^"\\\n]{{1,{ABOUT_CAP}}}')
_EVERY = re.compile(r"([1-9]\d*)min")
# An `OnCalendar=` that repeats every N minutes of each hour, as `*:0/5` or `*-*-* *:07/15:00`.
_MINUTE_STEP = re.compile(r"(?:\*-\*-\* )?\*:(\d{1,2})/([1-9]\d?)(?::00)?")
_SCHEDULE = ("on_calendar", "every", "deadline_s")
# Every setting a timer `_timer` writes holds.
_WRITTEN_KEYS = frozenset({"Description", "OnCalendar", "AccuracySec", "WantedBy"})
_DEADLINES = (
    r"^\s*(?:Environment=)?(?:DEADLINE_S|deadline_s)\s*=\s*(\d+)$",
    r'"deadline_s":\s*(\d+)',
    r"--deadline-s (\d+)",
    # A unit writes `%%s`, systemd's escape for the `%s` a script writes.
    r'write_check_textfile {check} \S+ "\$\(date \+%%?s\)" (\d+)',
)


def component_checks(
    spec: dict, lender: Mapping[str, dict], where: object
) -> dict[str, dict]:
    """Each check a component lists or borrows, with its schedule and deadline filled in.

    Args:
        spec: The parsed `component.yml`.
        lender: What this returned for the component `spec` borrows, empty when it borrows none.
        where: What a refusal names, such as the component's directory.

    Raises:
        RenderRefused: An entry is malformed, names a timer the component's `enable:` map does
            not hold, or has no one schedule and deadline.
    """
    enable = spec.get("enable") or {}
    own = spec.get("checks") or {}
    if not isinstance(own, dict):
        raise RenderRefused(f"{where}: checks {own!r} is not a map")
    for name, entry in own.items():
        if not _NAME.fullmatch(str(name)) or not _valid(entry):
            raise RenderRefused(
                f"{where}: checks entry {name!r}: {entry!r} is not a check name mapped "
                f"to {{timer, about: <up to {ABOUT_CAP} characters>, "
                f"severity: {' | '.join(SEVERITIES)}, own_rule: <alert>, "
                "on_calendar: <text> or every: <N>min, deadline_s: <seconds>}"
            )
        if entry["timer"] not in enable:
            raise RenderRefused(
                f"{where}: check {name!r} names {entry['timer']!r}, which the "
                "component's enable map does not hold"
            )
    borrowed = {n: e for n, e in lender.items() if e["timer"] in enable}
    return borrowed | {
        name: entry | _schedule(name, entry["timer"], own, where)
        for name, entry in own.items()
    }


def _valid(entry: object) -> bool:
    """Whether every key and value of `entry` is one the map takes."""
    if not isinstance(entry, dict) or not {"timer", "about"} <= set(entry):
        return False
    if set(entry) - {field.name for field in dataclasses.fields(Check)}:
        return False
    texts = {"timer": ".+", "about": _ABOUT, "severity": "|".join(SEVERITIES)}
    texts |= {"own_rule": _ALERT, "on_calendar": ".+", "every": _EVERY}
    return all(
        type(value) is int
        if key == "deadline_s"
        else isinstance(value, str) and re.fullmatch(texts[key], value)
        for key, value in entry.items()
    )


def _schedule(name: str, timer: str, checks: dict[str, dict], where: object) -> dict:
    """The `on_calendar` or `every`, and the `deadline_s`, of the check `name` that `timer` runs."""
    owners = [
        entry
        for entry in checks.values()
        if entry["timer"] == timer and ("on_calendar" in entry or "every" in entry)
    ]
    if len(owners) != 1 or ("on_calendar" in owners[0]) == ("every" in owners[0]):
        raise RenderRefused(
            f"{where}: check {name!r}: exactly one entry that names {timer} takes "
            "on_calendar or every, and only one of the two"
        )
    found = {key: owners[0][key] for key in _SCHEDULE if key in owners[0]}
    if "deadline_s" in checks[name]:
        found["deadline_s"] = checks[name]["deadline_s"]
    if "deadline_s" not in found:
        period_s = _period_s(**found)
        if period_s is None:
            raise RenderRefused(
                f"{where}: check {name!r}: its schedule does not repeat every N minutes, so "
                "its entry takes a deadline_s"
            )
        found["deadline_s"] = 2 * period_s + 300
    return found


def _period_s(on_calendar: str = "", every: str = "") -> int | None:
    """The seconds between two runs, or None when the schedule is not one of every N minutes."""
    if every:
        return 60 * int(every.removesuffix("min"))
    step = _MINUTE_STEP.fullmatch(on_calendar)
    if step is None:
        return None
    start, minutes = int(step[1]), int(step[2])
    return 60 * minutes if 60 % minutes == 0 and start < minutes else None


def add_checks(package: Package, directory: Path, checks: dict[str, dict]) -> None:
    """Record in `package` each of `checks` whose timer it enables, and write the missing timers.

    Args:
        package: The package, once the component's files and enable links are in it.
        directory: The component's directory, which a refusal and a written timer name.
        checks: `component_checks` with its Jinja expanded in the host's context.

    Raises:
        RenderRefused: Another component of the package lists one of the checks.
    """
    enabled = package.enable_links()
    written = set()
    for name, entry in checks.items():
        check = Check(**entry)
        if check.timer not in enabled:
            continue
        if name in package.checks:
            raise RenderRefused(f"{package.name}: two components list check {name!r}")
        package.checks[name] = check
        unit = str(UNIT_DIR / check.timer)
        if unit not in package.files:
            package.files[unit] = (_timer(directory.name, check).encode(), 0o644)
            written.add(unit)
        elif unit not in written and _holds_only_a_schedule(
            package.files[unit][0].decode()
        ):
            raise RenderRefused(
                f"{directory.name}: {check.timer} holds only a schedule, which its `checks:` "
                "entry gives, so delete the file and its `files:` entry"
            )


def _holds_only_a_schedule(unit: str) -> bool:
    """Whether `unit` is an `OnCalendar=` timer with no setting `_timer` would not write."""
    keys = {
        line.partition("=")[0].strip()
        for line in unit.splitlines()
        if "=" in line and not line.startswith(("#", ";"))
    }
    return "OnCalendar" in keys and keys <= _WRITTEN_KEYS


def _timer(component: str, check: Check) -> str:
    """The unit of a timer that has a schedule and no other setting."""
    if check.on_calendar is None:
        raise RenderRefused(
            f"{component}: {check.timer} counts from its last run, so the component ships its "
            "file, which says when the first run is"
        )
    return f"""\
# Written from this timer's entry under `checks:` in hosts/components/{component}/component.yml.
[Unit]
Description=Schedule of {check.timer.removesuffix(".timer")}.service

[Timer]
OnCalendar={check.on_calendar}
AccuracySec=1s

[Install]
WantedBy=timers.target
"""


def producer_text(package: Package, timer: str) -> str:
    """The text of the service `timer` starts and of each packaged file that service names.

    Raises:
        RenderRefused: The package ships no such service.
    """
    service = str(UNIT_DIR / f"{timer.removesuffix('.timer')}.service")
    if service not in package.files:
        raise RenderRefused(f"{package.name}: {timer} has no {service}")
    unit = package.files[service][0].decode()
    reached = sorted(set(_PATH.findall(unit)) & package.files.keys())
    return "\n".join([unit, *(package.files[path][0].decode() for path in reached)])


def deadline(package: Package, check: str, entry: Check) -> int:
    """The deadline in seconds that the producer `entry.timer` starts writes for `check`.

    Raises:
        RenderRefused: The producer does not name the check, holds no one deadline, or does not
            carry what the entry gives.
    """
    timer = entry.timer
    text = producer_text(package, timer)
    if check not in text:
        raise RenderRefused(
            f"{package.name}: nothing {timer} starts names check {check!r}"
        )
    found = {
        int(value)
        for pattern in _DEADLINES
        for value in re.findall(pattern.replace("{check}", check), text, re.M)
    }
    if len(found) != 1:
        raise RenderRefused(
            f"{package.name}: check {check!r}: what {timer} starts holds the deadlines "
            f"{sorted(found)}, not exactly one"
        )
    [seconds] = found
    unit = package.files[str(UNIT_DIR / timer)][0].decode()
    setting, want = (
        ("OnUnitActiveSec", entry.every)
        if entry.every
        else ("OnCalendar", entry.on_calendar)
    )
    held = re.findall(rf"^{setting}=(.*)$", unit, re.M)
    if held != [want]:
        raise RenderRefused(
            f"{package.name}: check {check!r}: {timer} has {setting} {held}, not the "
            f"entry's {want!r}"
        )
    if seconds != entry.deadline_s:
        raise RenderRefused(
            f"{package.name}: check {check!r}: what {timer} starts writes the deadline "
            f"{seconds}, not the entry's {entry.deadline_s}"
        )
    return seconds


def add_check_list(package: Package) -> None:
    """Install the textfile that lists each of `package.checks` with its deadline.

    Raises:
        RenderRefused: A check's deadline cannot be read from its producer.
    """
    if not package.checks:
        return
    lines = [
        f"# HELP {SERIES} Deadline of a check the host package expects to report.",
        f"# TYPE {SERIES} gauge",
    ]
    info = [
        f"# HELP {INFO} The unit that runs a check, and what the check is about.",
        f"# TYPE {INFO} gauge",
    ]
    for check, entry in sorted(package.checks.items()):
        labels = {"check": check, "severity": entry.severity}
        if entry.own_rule:
            labels["own_rule"] = entry.own_rule
        lines.append(_sample(SERIES, labels, deadline(package, check, entry)))
        unit = entry.timer.removesuffix(".timer")
        info.append(
            _sample(INFO, {"check": check, "unit": unit, "about": entry.about}, 1)
        )
    package.files[CHECK_LIST] = (("\n".join(lines + info) + "\n").encode(), 0o644)


def _sample(series: str, labels: dict[str, str], value: int) -> str:
    rendered = ",".join(f'{name}="{text}"' for name, text in labels.items())
    return f"{series}{{{rendered}}} {value}"
