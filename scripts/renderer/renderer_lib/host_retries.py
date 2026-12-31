"""Refuse a host package whose timer or failure hook would page the operator on one failure.

A service that a timer starts, that names `OnFailure=`, or that is a oneshot must take a second
reading before it pages. One of these gives it that reading:

- `X-HomelabRerun=yes` on a unit that names no `OnFailure=`. The 5-minute failed-unit check
  starts it again once;
- `Restart=` with no `OnFailure=`, or with `RestartMode=direct`, which holds the hook back until
  the start limit is reached;
- a producer that calls `recheck_if_down`, the function of homelab-check-lib.sh and of host_lib,
  or the library's `finish_check` with `CHECK_ONCE` set nowhere, on a unit that does not turn
  the second reading off with `HOMELAB_RECHECK=1`;
- a timer that fires at least every 15 minutes, on a unit that names no `OnFailure=`. The next
  run clears the failure before `SystemdUnitsFailed` posts. A check's own verdict posts sooner,
  so a check needs `severity: warning` and a run at least every 10 minutes.

Any other service needs a line in its `component.yml`, with the reason, under one of two keys::

    second_reading:                 # a second reading the render cannot recognise
      homelab-builder.service: The script runs again a minute after a new failure.
    one_failure_pages:              # no second reading, by a decision
      homelab-reboot.service: A second run would restart the host outside its window.

A line for a service that needs none is refused, so neither list can go stale.
"""

import re
from collections.abc import Mapping
from pathlib import Path

from renderer.renderer_lib.cluster import RenderRefused
from renderer.renderer_lib.host_checks import producer_text
from renderer.renderer_lib.host_manifest import UNIT_DIR
from renderer.renderer_lib.host_package import Package

RETRY_KEYS = ("second_reading", "one_failure_pages")
# A warning waits 15 minutes in Alertmanager before its first message, and `SystemdUnitsFailed`
# holds for 10 more. Each bound leaves room for one missed scrape.
CHECK_PERIOD_S = 600
UNIT_PERIOD_S = 900

# A call, in Bash or in Python, never a function's definition.
_RECHECK = re.compile(r"recheck_if_down(?: [\"\d]|\((?!\)))")
_FINISH = re.compile(r"^[^#\n]*\bfinish_check [\"$a-z]", re.M)
_SPAN = re.compile(r"(\d+)(s|sec|min|h)?")
_SECONDS = {None: 1, "s": 1, "sec": 1, "min": 60, "h": 3600}
_EVERY_MINUTES = re.compile(r"(?:\*-\*-\* )?\*:\d{1,2}/(\d{1,2})(?::\d\d)?")
_EVERY_MINUTE = re.compile(r"(?:\*-\*-\* )?\*:\*:\d\d")


def add_retry_reasons(
    package: Package, directory: Path, spec: Mapping[str, object]
) -> None:
    """Record the services `spec` names under a retry key, for those the package ships.

    Raises:
        RenderRefused: A key does not map service names to reasons, or a service is named twice.
    """
    for key in RETRY_KEYS:
        rows = spec.get(key) or {}
        if not isinstance(rows, dict) or not all(
            str(unit).endswith(".service") and isinstance(why, str) and why.strip()
            for unit, why in rows.items()
        ):
            raise RenderRefused(
                f"{directory}: {key} is not a map of service names to reasons"
            )
        for unit in rows:
            if unit in package.retry_reasons:
                raise RenderRefused(f"{directory}: {unit} has two retry reasons")
            if str(UNIT_DIR / unit) in package.files:
                package.retry_reasons[unit] = key


def check_retries(package: Package) -> None:
    """Refuse the package when a service pages on one failure, or a reason covers nothing.

    Raises:
        RenderRefused: Names each such service.
    """
    single = {unit for unit in _judged(package) if not _reads_twice(package, unit)}
    problems = [
        f"{unit} pages on one failure: set X-HomelabRerun=yes, call recheck_if_down or finish_check, "
        f"or give a reason under {' or '.join(RETRY_KEYS)}"
        for unit in sorted(single - package.retry_reasons.keys())
    ]
    problems += [
        f"{unit} needs no {package.retry_reasons[unit]} reason"
        for unit in sorted(package.retry_reasons.keys() - single)
    ]
    if problems:
        raise RenderRefused(f"{package.name}: {'; '.join(problems)}")


def _judged(package: Package) -> set[str]:
    """The services a timer of the package starts, those that name `OnFailure=`, and oneshots."""
    services = {unit for unit in package.units() if unit.endswith(".service")}
    timed = {service for timer in _timers(package) if (service := _service(timer))}
    hooked = {unit for unit in services if _values(package, unit, "OnFailure")}
    oneshots = {u for u in services if _values(package, u, "Type") == ["oneshot"]}
    return (timed & services) | hooked | oneshots


def _timers(package: Package) -> list[str]:
    shipped = package.units()
    return [
        unit
        for unit in package.enable_links()
        if unit.endswith(".timer") and unit in shipped
    ]


def _service(timer: str) -> str:
    return f"{timer.removesuffix('.timer')}.service"


def _values(package: Package, unit: str, key: str) -> list[str]:
    text = package.files[str(UNIT_DIR / unit)][0].decode()
    return re.findall(rf"^{key}=(.+)$", text, re.M)


def _reads_twice(package: Package, service: str) -> bool:
    hook = _values(package, service, "OnFailure")
    if not hook and _values(package, service, "X-HomelabRerun") == ["yes"]:
        return True
    direct = _values(package, service, "RestartMode") == ["direct"]
    if _values(package, service, "Restart") and (direct or not hook):
        return True
    timer = f"{service.removesuffix('.service')}.timer"
    text = producer_text(package, timer)
    finishes = _FINISH.search(text) and "CHECK_ONCE=" not in text
    if (_RECHECK.search(text) or finishes) and "HOMELAB_RECHECK=1\n" not in text:
        return True
    if hook or timer not in _timers(package):
        return False
    checks = [entry for entry in package.checks.values() if entry.timer == timer]
    if any(entry.severity == "critical" for entry in checks):
        return False
    return _period_s(package, timer) <= (CHECK_PERIOD_S if checks else UNIT_PERIOD_S)


def _period_s(package: Package, timer: str) -> float:
    """The seconds between two runs, or infinity for a schedule of hours, days or weeks."""
    for key in ("OnUnitActiveSec", "OnUnitInactiveSec"):
        for value in _values(package, timer, key):
            if span := _SPAN.fullmatch(value):
                return int(span[1]) * _SECONDS[span[2]]
    for value in _values(package, timer, "OnCalendar"):
        if _EVERY_MINUTE.fullmatch(value):
            return 60
        if step := _EVERY_MINUTES.fullmatch(value):
            return 60 * int(step[1])
    return float("inf")
