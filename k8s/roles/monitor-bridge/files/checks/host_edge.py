"""Edge checks for monitor-bridge: speedtest-tracker's newest result row.

Reads config as
`cfg.X` and its streak counters as `src.state` (`bridge.streaks.State`). Every HTTP query goes
through the `src` argument (`bridge.sources.Sources`), which a test replaces with a `FakeSources`.
The verdict it from-imports from verdicts.host is patched on THIS module, where it is bound. Rule
and enforcement: bridge/config.py's header.

The Pi's resource pressure is a set of rules, not checks: the `hosts` rules (`PiMemoryLow`,
`PiDiskFull`, `PiFilesystemReadOnly`, `PiMetricsMissing`) page it through Alertmanager.
"""

from bridge.config import Config
from bridge.sources import Sources
import bridge.streaks
from bridge.types import CheckResult, as_object, as_object_list
from verdicts.host import speedtest_verdict


def check_speedtest(cfg: Config, src: Sources) -> tuple[bool, str]:
    """Judge speedtest-tracker's newest result row (the SPEEDTEST_* env block in bridge/config_host.py).

    Empty URL/token -> disabled (stays up), like check_ha_heartbeat.

    NO CONSECUTIVE-CYCLE HYSTERESIS ON THE VERDICT, deliberately. The app runs every 6h and
    this loop every 5 min, so a cycle streak would re-read the
    IDENTICAL row up to 72 times: it would delay the page by N*INTERVAL and prove nothing new
    about the run. The floor arm has hysteresis in a different unit — SPEEDTEST_FLOOR_CONSECUTIVE
    counts RESULTS, read from the API's own history in one fetch, so each one is a fresh
    measurement. It applies to the floor arm alone; the status and age arms still judge the
    newest row on sight.

    The FETCH failure does ride a cycle streak, because the app restarting under a deploy is a
    genuine transient — the same split check_ha_heartbeat draws, for the same reason. `speedtest`
    is also in STARTUP_GRACE, which covers the post-reboot cycle where the app has not finished
    booting.
    """
    if not cfg.SPEEDTEST_URL or not cfg.SPEEDTEST_TOKEN:
        return True, "speedtest monitoring disabled (no URL/token)"
    # DECIDED: the verdict reads the REST API, not Prometheus, although Prometheus scrapes the
    # same app. The scrape carries no timestamp, so the staleness arm, which alone catches a dead
    # scheduler behind a Ready pod, could only be inferred from it.
    try:
        # sort=-created_at, because the default order is ASCENDING and would hand back the
        # OLDEST row in the 30-day window — a stale-forever reading that looks like a verdict.
        # The page holds SPEEDTEST_FLOOR_CONSECUTIVE rows, not one: the floor arm's hysteresis
        # is a run of RESULTS and this fetch is where that history comes from. rows[0] is still
        # the newest, so every other arm is unaffected.
        payload = src.get_json(
            cfg.SPEEDTEST_URL
            + "/api/v1/results?sort=-created_at&page%5Bsize%5D="
            + str(max(1, cfg.SPEEDTEST_FLOOR_CONSECUTIVE)),
            headers={
                "Authorization": "Bearer " + cfg.SPEEDTEST_TOKEN,
                "Accept": "application/json",
            },
        )
    except Exception as e:
        src.state.down_streaks["speedtest"], ok, msg = bridge.streaks.down_streak(
            src.state.down_streaks.get("speedtest", 0),
            cfg.SPEEDTEST_CONSECUTIVE,
            "speedtest API unreachable: %s" % e,
            "deploy/restart grace",
        )
        return CheckResult(ok, msg, ["API unreachable"])
    src.state.down_streaks["speedtest"] = 0
    # Outside the `try`: a wrong-shaped body is a reply bug, not an unreachable API, and must page
    # now rather than ride the deploy grace.
    rows = as_object_list(
        as_object(payload, "speedtest results").get("data") or [],
        "speedtest results data",
    )
    # DECIDED: the check cannot tell a failing Ookla run from a stopped scheduler, and this
    # repo accepts that, because speedtest-tracker writes no row for a failed run.
    return speedtest_verdict(
        rows[0] if rows else None,
        cfg.SPEEDTEST_DOWNLOAD_MIN_MBPS,
        cfg.SPEEDTEST_MAX_AGE_H,
        prev_rows=rows[1:],
        floor_consecutive=cfg.SPEEDTEST_FLOOR_CONSECUTIVE,
    )
