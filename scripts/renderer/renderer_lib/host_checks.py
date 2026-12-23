"""The list of checks a host package installs, which Prometheus reads as what should report.

A `component.yml` names each check its timers run::

    checks:
      apt-autoremove: {timer: homelab-apt-autoremove.timer}
      disk-health: {timer: homelab-disk-health.timer, severity: critical}
      systemd-units: {timer: homelab-systemd-units.timer, own_rule: SystemdUnitsFailed}

`timer` is a key of the component's own `enable:` map. A check is expected on a host exactly when
the host's package enables that timer, so an entry carries no `when:`. `severity` is `warning`
unless it says `critical`. `own_rule` names the alert that judges the check's verdict in place of
`CheckFailed`; `CheckNotReporting` still covers the check.

The deadline is read from the producer: the timer's service, and the packaged files that service
names. The render fails when they do not name the check or do not hold exactly one deadline.

The list ships as a static textfile. It never comes from the result files, because a missing
result file would then remove its own expectation.
"""

import re
from pathlib import Path

from renderer.renderer_lib.cluster import RenderRefused
from renderer.renderer_lib.host_manifest import UNIT_DIR
from renderer.renderer_lib.host_package import Package

CHECK_LIST = "/var/lib/node-exporter-textfile/homelab-expected-checks.prom"
SERIES = "homelab_check_expected_deadline_seconds"
SEVERITIES = ("warning", "critical")

_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
_ALERT = re.compile(r"[A-Z][A-Za-z0-9]*")
_PATH = re.compile(r"/[\w./@-]+")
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
    for check, entry in checks.items():
        if (
            not isinstance(entry, dict)
            or not {"timer"} <= set(entry) <= {"timer", "severity", "own_rule"}
            or not _NAME.fullmatch(str(check))
            or entry.get("severity", "warning") not in SEVERITIES
            or not _ALERT.fullmatch(str(entry.get("own_rule", "X")))
        ):
            raise RenderRefused(
                f"{directory}: checks entry {check!r}: {entry!r} is not a check name mapped "
                f"to {{timer, severity: {' | '.join(SEVERITIES)}, own_rule: <alert>}}"
            )
        if entry["timer"] not in (spec.get("enable") or {}):
            raise RenderRefused(
                f"{directory}: check {check!r} names {entry['timer']!r}, which the "
                "component's enable map does not hold"
            )
        if entry["timer"] not in package.enable_links():
            continue
        if check in package.checks:
            raise RenderRefused(f"{package.name}: two components list check {check!r}")
        package.checks[check] = entry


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


def deadline(package: Package, check: str, timer: str) -> int:
    """The deadline in seconds that the producer `timer` starts writes for `check`.

    Raises:
        RenderRefused: The producer does not name the check, or holds no one deadline.
    """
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
    return found.pop()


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
    for check, entry in sorted(package.checks.items()):
        labels = {"check": check, "severity": entry.get("severity", "warning")}
        if "own_rule" in entry:
            labels["own_rule"] = entry["own_rule"]
        rendered = ",".join(f'{name}="{value}"' for name, value in labels.items())
        seconds = deadline(package, check, entry["timer"])
        lines.append(f"{SERIES}{{{rendered}}} {seconds}")
    package.files[CHECK_LIST] = (("\n".join(lines) + "\n").encode(), 0o644)
