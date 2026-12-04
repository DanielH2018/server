"""Service checks for monitor-bridge.

Covers n8n, the *arrs, Bazarr, Prowlarr, Maintainerr and the Home Assistant
heartbeat with its ip_ban arm.

Slice 7 of the check.py split. Reads config as `cfg.X`, queries through its `src` argument
(`bridge.sources.Sources`, which a test replaces with a fake) and reads its streak counters as
`src.state` (`bridge.streaks.State`), which every fake carries zeroed; the verdicts it
from-imports from verdicts.service are patched on THIS module, where they are bound. Rule
and enforcement: bridge/config.py's header.
"""

from datetime import datetime, timezone
import time

from bridge.config import Config
from bridge.sources import Sources
import bridge.streaks
from bridge.common import sanitize
from bridge.parsing import parse_duration
from bridge.types import CheckResult, as_object, as_object_list, optional_object
from verdicts.service import (
    ha_ban_verdict,
    ha_heartbeat_fresh,
    indexers_down,
    maintainerr_errors,
    maintainerr_window_s,
    n8n_update_streaks,
    n8n_verdict,
    queue_warnings,
)


# checks: each returns (ok, msg)


def check_n8n(
    cfg: Config, src: Sources, now: datetime | None = None
) -> tuple[bool, str]:
    """Consecutive failures of active ("Prod") n8n workflows (streak accumulated across cycles).

    Polls the n8n public API on the internal network (X-N8N-API-KEY header, no Authelia). n8n
    doesn't save successful executions, so the per-workflow failure streak lives in
    src.state.n8n_streaks and is advanced by n8n_update_streaks each cycle; n8n_verdict
    turns it into the page decision. Empty N8N_API_KEY -> disabled (stays up) so it never
    false-pages before the operator sets the key. An unreachable/erroring API raises -> the loop
    renders it down with the error (a dead API surfaces, not silent-green).
    """
    if not cfg.N8N_API_KEY:
        return True, "n8n monitoring disabled (no API key)"
    headers = {"X-N8N-API-KEY": cfg.N8N_API_KEY}
    workflows = as_object(
        src.get_json(
            cfg.N8N_URL + "/api/v1/workflows?active=true&limit=250", headers=headers
        ),
        "n8n workflows",
    )
    executions = as_object(
        src.get_json(
            cfg.N8N_URL + "/api/v1/executions?status=error&limit=100", headers=headers
        ),
        "n8n executions",
    )
    streaks = n8n_update_streaks(
        workflows,
        executions,
        src.state.n8n_streaks,
        now if now is not None else datetime.now(timezone.utc),
        parse_duration(cfg.N8N_FAIL_WINDOW),
    )
    return n8n_verdict(
        streaks, cfg.N8N_CONSECUTIVE_MAX, cfg.N8N_SYSTEMIC_STREAK, cfg.N8N_SYSTEMIC_MAX
    )


def check_arr_queue(
    cfg: Config, src: Sources, now: datetime | None = None
) -> tuple[bool, str]:
    """Sonarr/Radarr queue warning/blocked-import watchdog (see queue_warnings).

    Empty SONARR_API_KEY/RADARR_API_KEY independently skip that app (like the multi-webhook
    Discord check); both empty -> disabled (stays up), like check_n8n.

    **An unreachable *arr API is caught HERE, and that diverges from check_n8n/check_scrutiny
    on purpose.** Those let the error bubble to `_evaluate`, which renders it `down` with no
    grace. The *arrs are different in one respect that matters: they are Deployments this same
    bridge watches rolling, so their API refuses connections every time k3s replaces the pod —
    a fetch error co-timed with a k3s Workload Health `radarr(1)` episode is a rollout being
    reported twice. `ARR_FETCH_CONSECUTIVE` holds `up` through that and pages on a *arr that stays
    unreachable. Do not restore the bubbling convention here without also removing that knob.

    The QUEUE verdict below is deliberately ungraced: a poisoned release sitting in the queue
    is not a transient, and delaying it is what this check exists to prevent.
    pageSize=250 mirrors n8n's page cap — ample for a homelab queue.

    The ONE exception to that ungraced queue verdict is Sonarr's self-clearing title hold,
    held for `ARR_TITLE_HOLD_GRACE_H`. It is not a fault waiting to be diagnosed:
    Sonarr applies it and releases it itself, and the four conditions that turn the hold off are
    in queue_warnings.

    `src.get_json` is the *arr boundary; a test hands in a fake. `now` is the injectable clock
    the title-hold grace is measured against; None means real time.
    """
    apps = [
        (
            "Sonarr",
            cfg.SONARR_URL
            + "/api/v3/queue?includeUnknownSeriesItems=true&pageSize=250",
            cfg.SONARR_API_KEY,
        ),
        (
            "Radarr",
            # includeUnknownMovieItems is Radarr's spelling of Sonarr's includeUnknownSeriesItems;
            # both default FALSE and hide the unmapped queue items this check is for.
            cfg.RADARR_URL + "/api/v3/queue?includeUnknownMovieItems=true&pageSize=250",
            cfg.RADARR_API_KEY,
        ),
    ]
    configured = [a for a in apps if a[2]]
    if not configured:
        return True, "arr queue monitoring disabled (no API keys)"
    offenders = []
    for app_name, url, api_key in configured:
        try:
            data = src.get_json(url, headers={"X-Api-Key": api_key})
        except Exception as e:
            # The FETCH rides a streak; the queue verdict below does not. See the docstring.
            count, held, note = bridge.streaks.down_streak(
                src.state.down_streaks.get("arr_queue_fetch", 0),
                cfg.ARR_FETCH_CONSECUTIVE,
                "%s unreachable: %s" % (app_name, e),
                "rollout",
            )
            src.state.down_streaks["arr_queue_fetch"] = count
            return CheckResult(held, note, ["%s unreachable" % app_name])
        offenders.extend(
            queue_warnings(
                as_object(data, "%s queue" % app_name),
                app_name,
                now,
                cfg.ARR_TITLE_HOLD_GRACE_H,
            )
        )
    src.state.down_streaks["arr_queue_fetch"] = 0
    if offenders:
        desc = "; ".join(
            "[%s] %s — %s" % (app, sanitize(title), sanitize(reason))
            for app, title, reason in offenders[:5]
        )
        return CheckResult(
            False,
            "%d queue item(s) need review: %s" % (len(offenders), desc),
            ["%s: %s" % (app, sanitize(title)) for app, title, _ in offenders],
        )
    return True, "queue clean (%s)" % ", ".join(a[0] for a in configured)


def bazarr_problems(status: dict | None, health: dict | None) -> list[tuple[str, str]]:
    """Problems from Bazarr's /api/system/status and /api/system/health payloads.

    Pure, so the reject case is testable without a live Bazarr. Each problem is a
    `(member, message)` pair: the member is `<peer> API key` or the health item's object.

    The peer-version fields are the interesting half. Bazarr fills `sonarr_version` /
    `radarr_version` by calling each app with ITS OWN stored copy of that app's API key, so a
    key Bazarr no longer holds correctly leaves the field empty while everything else about
    Bazarr still looks healthy. A working field reads like `sonarr_version='4.0.17.2952'`.

    An ABSENT field is not the same as an empty one and is deliberately ignored: Bazarr omits
    the key entirely when that integration is switched off, and alerting on a peer the operator
    turned off would page forever. Empty-but-present is the broken case.
    """
    problems = []
    data = (status or {}).get("data") or {}
    for peer in ("sonarr", "radarr"):
        field = "%s_version" % peer
        if field not in data:
            continue
        if not str(data.get(field) or "").strip():
            problems.append(
                (
                    "%s API key" % peer,
                    "bazarr cannot reach %s (empty %s — stale API key in bazarr's own "
                    "config?)" % (peer, field),
                )
            )
    for item in (health or {}).get("data") or []:
        member = sanitize(item.get("object"))
        problems.append((member, "%s: %s" % (member, sanitize(item.get("issue")))))
    return problems


def check_bazarr(cfg: Config, src: Sources) -> tuple[bool, str]:
    """Bazarr's own health, and whether it can still talk to Sonarr and Radarr.

    Bazarr is the one *arr with no exporter, so a stale key of its own surfaces only as an OOM
    about 90 minutes later. Sonarr's and Radarr's own stale keys show up immediately as failing
    exportarr scrapes.

    NOT an exportarr sidecar, deliberately. exportarr does speak bazarr, but at the pinned
    v2.3.0 its collector always performs the full episode-subtitle walk — upstream measures
    that in "tens of seconds", spent inside Bazarr — and v2.3.0 predates the
    overlapping-collection skip that upstream added specifically to stop concurrent walks
    stacking (their "bazarr CPU drainage" issue). Pointing that at the workload that had
    just OOM-killed would risk causing the failure this exists to detect. These two endpoints
    cost 477 and 13 bytes and take 2-7 ms.

    Empty BAZARR_API_KEY -> disabled (stays up), like check_n8n. An unreachable Bazarr is NOT
    caught here — it bubbles up and _evaluate renders it `down` with the error, the
    check_prowlarr_indexers/check_n8n convention (check_arr_queue departs from that convention —
    see its docstring). That covers the 401 a wrong key
    returns, which is itself the signal that Bazarr's API key in SOPS has gone stale.
    """
    if not cfg.BAZARR_API_KEY:
        return True, "bazarr monitoring disabled (no API key)"
    headers = {"X-API-KEY": cfg.BAZARR_API_KEY}
    status = optional_object(
        src.get_json(cfg.BAZARR_URL + "/api/system/status", headers=headers),
        "bazarr status",
    )
    health = optional_object(
        src.get_json(cfg.BAZARR_URL + "/api/system/health", headers=headers),
        "bazarr health",
    )
    problems = bazarr_problems(status, health)
    if problems:
        return CheckResult(
            False,
            "; ".join(message for _, message in problems[:5]),
            [member for member, _ in problems],
        )
    versions = as_object((status or {}).get("data") or {}, "bazarr status data")
    return True, "bazarr ok (sonarr %s, radarr %s)" % (
        versions.get("sonarr_version") or "n/a",
        versions.get("radarr_version") or "n/a",
    )


def check_maintainerr(
    cfg: Config, src: Sources, now: float | None = None
) -> tuple[bool, str]:
    """Maintainerr's ERROR and FATAL log lines since its startup grace (see maintainerr_errors).

    The running container's start time comes from kube-state-metrics, the error lines from Loki.
    A failed read leaves the row up with the error in its message.

    # DECIDED: fails OPEN on a Prometheus or Loki error. MaintainerrErrorsFound has no `for:`, so
    # a failing read would page a Loki or Prometheus outage as a Maintainerr fault; those outages
    # page through their own rules, and the window re-counts the missed lines once Loki answers.
    """
    try:
        started = src.prom_scalar(
            'max(kube_pod_container_state_started{namespace="homelab",container="maintainerr"})'
        )
        if started is None:
            return maintainerr_errors(
                None, None, cfg.MAINTAINERR_WINDOW_S, cfg.MAINTAINERR_STARTUP_GRACE_S
            )
        uptime_s = (now if now is not None else time.time()) - started
        count = None
        if uptime_s > cfg.MAINTAINERR_STARTUP_GRACE_S:
            window_s = maintainerr_window_s(
                uptime_s, cfg.MAINTAINERR_WINDOW_S, cfg.MAINTAINERR_STARTUP_GRACE_S
            )
            count = src.loki_count(
                cfg.MAINTAINERR_ERROR_SELECTOR, "%ds" % int(window_s)
            )
    except Exception as e:
        return True, "maintainerr error check unavailable (%s)" % e
    return maintainerr_errors(
        count, uptime_s, cfg.MAINTAINERR_WINDOW_S, cfg.MAINTAINERR_STARTUP_GRACE_S
    )


def check_prowlarr_indexers(cfg: Config, src: Sources) -> tuple[bool, str]:
    """Prowlarr sustained-indexer watchdog (see indexers_down).

    Pages only when an indexer has been failing >= PROWLARR_INDEXER_MIN_DOWN_MIN, not on the
    brief flaps public trackers throw that self-clear inside Prowlarr's backoff.

    Empty PROWLARR_API_KEY -> disabled (stays up), like check_n8n. An unreachable Prowlarr is NOT
    caught here — it bubbles up and _evaluate renders it `down` with the error (the
    check_n8n/check_bazarr convention; the sustained-failure grace is about indexer flaps, not
    the bridge's own reach). check_arr_queue does not share it — its *arrs are Deployments
    this bridge watches rolling, where a Prowlarr rollout is not a recurring source of pages. The all-indexers-down red error stays with Prowlarr's own in-app
    onHealthIssue notification, which arr-notification's seed declares and ArrNotificationsFailing
    pages on when its sends fail — this owns the per-indexer sustained signal Prowlarr can't express.
    """
    if not cfg.PROWLARR_API_KEY:
        return True, "prowlarr indexer monitoring disabled (no API key)"
    headers = {"X-Api-Key": cfg.PROWLARR_API_KEY}
    status = as_object_list(
        src.get_json(cfg.PROWLARR_URL + "/api/v1/indexerstatus", headers=headers),
        "prowlarr indexerstatus",
    )
    indexers = as_object_list(
        src.get_json(cfg.PROWLARR_URL + "/api/v1/indexer", headers=headers),
        "prowlarr indexers",
    )
    # A nameless indexer maps to "", which indexers_down replaces with "indexer <id>"; skipping it
    # would shrink the all-ok count.
    name_by_id: dict[int, str] = {}
    for indexer in indexers:
        indexer_id, name = indexer.get("id"), indexer.get("name")
        if isinstance(indexer_id, int):
            name_by_id[indexer_id] = name if isinstance(name, str) else ""
    offenders = indexers_down(
        status,
        name_by_id,
        datetime.now(timezone.utc),
        cfg.PROWLARR_INDEXER_MIN_DOWN_MIN,
        cfg.PROWLARR_INDEXER_IGNORE.split(","),
    )
    if offenders:
        desc = "; ".join("%s down %.0fm" % (sanitize(n), m) for n, m in offenders[:5])
        return CheckResult(
            False,
            "%d indexer(s) failing >=%gm: %s"
            % (len(offenders), cfg.PROWLARR_INDEXER_MIN_DOWN_MIN, desc),
            [sanitize(n) for n, _ in offenders],
        )
    return True, "all %d indexer(s) ok (none failing >=%gm)" % (
        len(name_by_id),
        cfg.PROWLARR_INDEXER_MIN_DOWN_MIN,
    )


def with_ha_ban(cfg: Config, src: Sources, ok: bool, msg: str) -> CheckResult:
    """Fold the ip_ban arm into a heartbeat verdict, ban winning the message.

    Folded into this check rather than given its own: a ban is an HA fault, which is what this
    check already reports.

    # DECIDED: fails OPEN on a Loki error rather than gating ha_heartbeat on Loki. A Loki gate
    # would suppress the WHOLE check during a Loki outage, which would blind the real heartbeat
    # — trading a live wedge-detector for a secondary arm is the wrong way round.
    # The ban arm also skips down_streak: down_streak exists to ride out a transient, and a ban is
    # a discrete event that either happened in the window or did not — a second cycle's confirmation
    # would add nothing. Note this arm reports the ban EVENT, not the ban STATE: it self-clears
    # HA_BAN_WINDOW after the ban is issued even though the entry survives in
    # /config/ip_bans.yaml. See the HA_BAN_WINDOW comment for why that is the only signal available.
    """
    arms = [] if ok else ["heartbeat"]
    try:
        banned = src.loki_count(cfg.HA_BAN_SELECTOR, cfg.HA_BAN_WINDOW)
    except Exception as e:
        return CheckResult(ok, "%s, ip_ban arm unavailable (%s)" % (msg, e), arms)
    ban_ok, ban_msg = ha_ban_verdict(banned, cfg.HA_BAN_WINDOW)
    if ban_ok:
        return CheckResult(ok, "%s, %s" % (msg, ban_msg), arms)
    return CheckResult(False, "%s | %s" % (ban_msg, msg), arms + ["ip_ban"])


def check_ha_heartbeat(
    cfg: Config, src: Sources, now: datetime | None = None
) -> CheckResult:
    """Poll HA's automation-driven heartbeat over the apps network (Bearer token).

    Empty HA_URL/HA_TOKEN -> disabled (stays up), like check_n8n.

    Hysteresis (HA_CONSECUTIVE, like DISCORD_CONSECUTIVE): a planned redeploy takes HA's REST
    API unreachable for ~120s and then leaves the automation scheduler a beat behind, so a
    single cycle can read unreachable OR stale — a transient that should NOT page. Only the
    HA_CONSECUTIVE'th consecutive down cycle pushes `down`; earlier ones push `up` with a
    "streak n/N" msg, and one fresh read resets the streak. A genuinely wedged or auth-broken
    HA stays bad across cycles and still pages. The unreachable-API exception is caught HERE
    (not left to run_once) so the recreate-window connection error rides the same grace as
    staleness — both are the deploy, not a wedge.
    """
    if not cfg.HA_URL or not cfg.HA_TOKEN:
        return CheckResult(True, "HA heartbeat monitoring disabled (no URL/token)")
    try:
        state = optional_object(
            src.get_json(
                cfg.HA_URL + "/api/states/" + cfg.HA_HEARTBEAT_ENTITY,
                headers={"Authorization": "Bearer " + cfg.HA_TOKEN},
            ),
            "HA heartbeat state",
        )
        ok, msg = ha_heartbeat_fresh(state, cfg.HA_HEARTBEAT_MAX_AGE_S, now=now)
    except (
        Exception
    ) as e:  # unreachable/auth -> route through the streak, don't page yet
        ok, msg = False, "HA API unreachable: %s" % e
    if ok:
        src.state.down_streaks["ha"] = 0
        return with_ha_ban(cfg, src, True, msg)
    src.state.down_streaks["ha"], ok, msg = bridge.streaks.down_streak(
        src.state.down_streaks.get("ha", 0),
        cfg.HA_CONSECUTIVE,
        msg,
        "deploy/restart grace",
    )
    return with_ha_ban(cfg, src, ok, msg)
