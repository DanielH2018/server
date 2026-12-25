"""The list of checks a host package installs, which Prometheus reads as what should report.

A `component.yml` names each check its timers run::

    checks:
      disk-health:
        timer: homelab-disk-health.timer
        severity: critical
        about: Watches the root disk. Down means its use is over the threshold or df failed.
      systemd-units:
        timer: homelab-systemd-units.timer
        own_rule: SystemdUnitsFailed
        about: Counts the host's failed systemd units.

`timer` is a key of the component's own `enable:` map. A check is expected on a host exactly when
the host's package enables that timer, so an entry carries no `when:`. `severity` is `warning`
unless it says `critical`. `own_rule` names the alert that judges the check's verdict in place of
`CheckFailed`; `CheckNotReporting` still covers the check. `about` is one line of at most
`ABOUT_CAP` characters that both alerts print: what the check does, and what a down verdict means.

An entry may also own what its timer and script need, `on_calendar` and `deadline_s`. The
component's templates read them as `checks["<check>"].on_calendar` and `.deadline_s`.

The deadline is read from the producer: the timer's service, and the packaged files that service
names. The render fails when they do not name the check, do not hold exactly one deadline, or do
not carry the `on_calendar` or `deadline_s` the entry gives.

The list ships as a static textfile. It never comes from the result files, because a missing
result file would then remove its own expectation. `about` and the timer's unit travel on a
second series, because a label of the first becomes a label of the alert.
"""

import dataclasses
import re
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
_DEADLINES = (
    r"^\s*(?:DEADLINE_S|deadline_s)\s*=\s*(\d+)$",
    r'"deadline_s":\s*(\d+)',
    r'write_check_textfile {check} \S+ "\$\(date \+%%s\)" (\d+)',
)


def add_checks(package: Package, directory: Path, spec: dict) -> None:
    """Record in `package` each entry of a component's `checks:` map.

    Raises:
        RenderRefused: An entry is malformed, names a timer the component's `enable:` map does
            not hold, or repeats a check another component lists on this host.
    """
    checks = spec.get("checks") or {}
    if not isinstance(checks, dict):
        raise RenderRefused(f"{directory}: checks {checks!r} is not a map")
    for name, entry in checks.items():
        check = _parse(entry) if _NAME.fullmatch(str(name)) else None
        if check is None:
            raise RenderRefused(
                f"{directory}: checks entry {name!r}: {entry!r} is not a check name mapped "
                f"to {{timer, about: <up to {ABOUT_CAP} characters>, "
                f"severity: {' | '.join(SEVERITIES)}, own_rule: <alert>, "
                "on_calendar: <text>, deadline_s: <seconds>}"
            )
        if check.timer not in (spec.get("enable") or {}):
            raise RenderRefused(
                f"{directory}: check {name!r} names {check.timer!r}, which the "
                "component's enable map does not hold"
            )
        if check.timer not in package.enable_links():
            continue
        if name in package.checks:
            raise RenderRefused(f"{package.name}: two components list check {name!r}")
        package.checks[name] = check


def _parse(entry: object) -> Check | None:
    """`entry` as a `Check`, or None when a key or a value is not one the map takes."""
    if not isinstance(entry, dict) or not {"timer", "about"} <= set(entry):
        return None
    if set(entry) - {field.name for field in dataclasses.fields(Check)}:
        return None
    check = Check(**entry)
    valid = (
        isinstance(check.timer, str)
        and isinstance(check.about, str)
        and _ABOUT.fullmatch(check.about) is not None
        and check.severity in SEVERITIES
        and (check.own_rule is None or _ALERT.fullmatch(str(check.own_rule)))
        and (check.on_calendar is None or isinstance(check.on_calendar, str))
        and (check.deadline_s is None or type(check.deadline_s) is int)
    )
    return check if valid else None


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
    calendars = re.findall(r"^OnCalendar=(.*)$", unit, re.M)
    if entry.on_calendar and calendars != [entry.on_calendar]:
        raise RenderRefused(
            f"{package.name}: check {check!r}: {timer} has OnCalendar {calendars}, not the "
            f"entry's {entry.on_calendar!r}"
        )
    if entry.deadline_s not in (None, seconds):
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
