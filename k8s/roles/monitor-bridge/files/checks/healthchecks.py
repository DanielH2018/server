"""The Healthchecks.io console against the schedules and graces the deadman doc declares.

docs/monitoring/alerting/healthchecks-io-deadman.md is the record of what each off-site dead-man check should carry,
but the values themselves live only in the Healthchecks.io console, which nothing in the repo can
set. The console can drift unnoticed: a check keeping `30 23` after its CronJob moves to `0 23`
goes DOWN every morning, and a daily Cron check needs a day to notice silence instead of 30
minutes.

This reads `GET /api/v3/checks/` with the project's READ-ONLY key and compares every documented
slug's schedule type, period or cron expression, timezone and grace against
`HEALTHCHECKS_EXPECTED`, which the env Secret renders from monitor-bridge's
`monitor_bridge_healthchecks_expected`. A paused check turns the row down too, and one that has
never been pinged is named in the note. Tests tie that list to the cron variables and to the
doc's table (tests/services/monitor_bridge/test_monitor_bridge_healthchecks_expected.py).

`bridge.streaks.cached_success` holds the cache: a success is cached for
HEALTHCHECKS_PROBE_INTERVAL_S (a day), a failure is never cached, so a red tile re-probes every
cycle and clears one cycle after the console is fixed.
"""

from collections.abc import Sequence

from bridge.config import Config
from bridge.sources import Sources
from bridge.streaks import ProbeCache, cached_success
from bridge.types import CheckResult, JsonObject, as_object_list


def fetch_checks(cfg: Config, src: Sources) -> list[JsonObject]:
    """The project's checks as the v3 API returns them. Raises on any transport or HTTP error.

    A read-only key gets the same fields a read-write key does minus the ping and management
    URLs: `slug`, `status`, `grace`, and `timeout` on a Simple check or `schedule` + `tz` on a
    Cron one.
    """
    body = src.get_json(
        cfg.HEALTHCHECKS_API_URL, {"X-Api-Key": cfg.HEALTHCHECKS_API_KEY}
    )
    checks = body.get("checks") if isinstance(body, dict) else None
    if not isinstance(checks, list):
        raise RuntimeError("response carries no `checks` list")
    return as_object_list(checks, "healthchecks checks")


def _describe(check: dict) -> str:
    if "timeout" in check:
        return "Simple %ss" % check["timeout"]
    return "Cron `%s` %s" % (check.get("schedule"), check.get("tz"))


def _slug_problems(want: dict, got: dict) -> list[str]:
    """Every field of one console check that differs from its expectation, as `field got≠want`."""
    slug = want["slug"]
    if want["kind"] == "simple":
        if "timeout" not in got:
            return [
                "%s: %s, expected Simple %ss" % (slug, _describe(got), want["timeout"])
            ]
        problems = []
        if int(got["timeout"]) != int(want["timeout"]):
            problems.append(
                "%s: period %ss, expected %ss" % (slug, got["timeout"], want["timeout"])
            )
    else:
        if "schedule" not in got:
            return [
                "%s: %s, expected Cron `%s` %s"
                % (slug, _describe(got), want["schedule"], want["tz"])
            ]
        problems = []
        if " ".join(str(got["schedule"]).split()) != " ".join(want["schedule"].split()):
            problems.append(
                "%s: schedule `%s`, expected `%s`"
                % (slug, got["schedule"], want["schedule"])
            )
        if got.get("tz") != want["tz"]:
            problems.append(
                "%s: tz %s, expected %s" % (slug, got.get("tz"), want["tz"])
            )
    if int(got.get("grace", -1)) != int(want["grace"]):
        problems.append(
            "%s: grace %ss, expected %ss" % (slug, got.get("grace"), want["grace"])
        )
    return problems


def healthchecks_verdict(
    live: list[dict], expected: Sequence[dict]
) -> tuple[bool, str]:
    """(ok, msg) for the console's checks against the documented expectations. Pure."""
    by_slug = {c.get("slug"): c for c in live}
    problems: list[str] = []
    drifted: list[str] = []
    never_pinged: list[str] = []
    for want in expected:
        got = by_slug.get(want["slug"])
        if got is None:
            found = ["%s: missing from the console" % want["slug"]]
        else:
            found = _slug_problems(want, got)
            if got.get("status") == "paused":
                found.append("%s: paused" % want["slug"])
            # Named only: the answer carries no creation date, so a check that is overdue for
            # its first ping reads the same as one added today.
            if got.get("status") == "new":
                never_pinged.append(want["slug"])
        if found:
            problems.extend(found)
            drifted.append(want["slug"])
    # DECIDED: an undocumented console check is named but does not page. Adding a check cannot
    # silence a documented dead-man, and this tile answers whether those are configured as the
    # doc says; a console experiment would otherwise page until the doc caught up.
    known = {w["slug"] for w in expected}
    extra = sorted(str(s) for s in by_slug if s not in known)
    extra_note = " (undocumented: %s)" % ", ".join(extra) if extra else ""
    if never_pinged:
        extra_note += " (never pinged: %s)" % ", ".join(never_pinged)
    if problems:
        return CheckResult(
            False,
            "Healthchecks.io console DRIFTED from docs/monitoring/alerting/healthchecks-io-deadman.md — %s — fix "
            "the console, or the doc and monitor_bridge_healthchecks_expected together%s"
            % ("; ".join(problems), extra_note),
            drifted,
        )
    return True, "Healthchecks.io console matches the doc (%d checks)%s" % (
        len(expected),
        extra_note,
    )


def check_healthchecks_drift(
    cfg: Config,
    src: Sources,
    now: float | None = None,
    probe: ProbeCache | None = None,
) -> tuple[bool, str]:
    """Throttled console drift check. (ok, msg).

    The console is read through `src` (`bridge.sources.Sources`) and `probe` is the cache: a
    test hands in a fake `src` and a fresh cache dict rather than patching this module. None reads
    `src.state.healthchecks_probe`, the per-process cache the pod uses.
    """
    probe = src.state.healthchecks_probe if probe is None else probe
    if not cfg.HEALTHCHECKS_API_KEY or not cfg.HEALTHCHECKS_EXPECTED:
        return (
            True,
            "Healthchecks.io drift check disabled (no API key or expected list)",
        )

    def read() -> CheckResult:
        try:
            live = fetch_checks(cfg, src)
        except Exception as e:
            return CheckResult(
                False,
                "failed to read the Healthchecks.io console — unverified: %s" % e,
                ["console unreadable"],
            )
        return CheckResult.of(healthchecks_verdict(live, cfg.HEALTHCHECKS_EXPECTED))

    return cached_success(probe, cfg.HEALTHCHECKS_PROBE_INTERVAL_S, now, read)
