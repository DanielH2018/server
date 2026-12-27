"""Service-health verdicts for check.py — n8n, the *arrs, Prowlarr, Home Assistant, host packages.

The Discord webhook verdict lives in verdicts/notify.py; it moved out of here because this
module had become the place a verdict landed when no sibling named its subject.

These decide; check.py fetches. Each takes its inputs as arguments and reads no module-level
config, which is what makes it safe to live here — see bridge/parsing.py's header for the rule
and why breaking it fails silently rather than loudly.

`n8n_update_streaks` is the one carrying state across cycles rather than judging a snapshot:
n8n does not save successful executions, so a consecutive-failure streak cannot be read from
one poll. It takes the state dict as an argument, which is what keeps it testable and lets it
live here.
"""

from collections.abc import Collection
from datetime import datetime, timedelta, timezone

from bridge.common import full_records, only_title_holds, sanitize
from bridge.types import CheckResult, as_object_list


def n8n_update_streaks(
    workflows_json: dict,
    executions_json: dict,
    state: dict,
    now: datetime,
    window_s: float,
) -> dict:
    """Advance per-workflow consecutive-failure streaks across check cycles.

    n8n doesn't record successful executions (EXECUTIONS_DATA_SAVE_ON_SUCCESS=none), so a
    streak can't be read from one snapshot — it's accumulated here. Per active ("Prod")
    workflow we find its most-recent error execution; the streak advances by one each time
    that id is NEW (a fresh failure since last cycle, so a single lingering failure isn't
    double-counted across cycles), and resets to 0 once the most-recent error ages past
    `window_s` (recovered / went idle) or no error is on record. `state` is a mutable
    {workflow_id: {"last_id", "streak"}} dict persisted across cycles. Returns
    {workflow_name: streak} for streak >= 1. Pure given (state, now) — unit-tested by
    driving cycles.

    Raises:
      RuntimeError: A reply has no `data` list. `state` is left as it was.
    """
    workflows = as_object_list(workflows_json.get("data"), "n8n workflows data")
    executions = as_object_list(executions_json.get("data"), "n8n executions data")
    active = {w["id"]: (w.get("name") or w["id"]) for w in workflows if w.get("active")}
    latest = {}
    for ex in executions:
        wid = ex.get("workflowId")
        if wid not in active:
            continue
        ts = ex.get("stoppedAt") or ex.get("startedAt")
        if not ts:
            continue
        cur = latest.get(wid)
        if cur is None or ts > cur[1]:  # RFC3339 'Z' timestamps sort lexicographically
            latest[wid] = (ex.get("id"), ts)
    for wid in list(state):  # forget workflows that are no longer active
        if wid not in active:
            del state[wid]
    cutoff = now - timedelta(seconds=window_s)
    result = {}
    for wid, name in active.items():
        st = state.setdefault(wid, {"last_id": None, "streak": 0})
        info = latest.get(wid)
        if info is None:
            st["last_id"], st["streak"] = None, 0
            continue
        eid, ts = info
        dt = datetime.fromisoformat(ts)
        if (
            dt.tzinfo is None
        ):  # n8n emits UTC 'Z'; assume UTC if a naive ts slips through
            dt = dt.replace(tzinfo=timezone.utc)
        if dt < cutoff:
            st["last_id"], st["streak"] = None, 0
            continue
        if eid != st["last_id"]:
            st["streak"] += 1
            st["last_id"] = eid
        result[name] = st["streak"]
    return result


def n8n_verdict(
    streaks: dict,
    consecutive_max: float,
    systemic_streak: float,
    systemic_max: float,
) -> tuple[bool, str]:
    """Pure: turn per-workflow failure streaks into an up/down verdict + message.

    Down if any single workflow has failed >= consecutive_max times in a row, OR if
    >= systemic_max workflows are each failing >= systemic_streak times — the n8n-wide catch
    that pages promptly as ONE alert (a broken n8n) instead of waiting for each workflow to
    reach consecutive_max, and instead of a per-workflow flood.
    """
    if not streaks:
        return True, "no active-workflow failures"
    ranked = sorted(streaks.items(), key=lambda nc: (-nc[1], nc[0]))
    systemic = [(n, c) for n, c in ranked if c >= systemic_streak]
    if len(systemic) >= systemic_max:
        names = ", ".join("%s (%d)" % (sanitize(n), c) for n, c in systemic[:5])
        return CheckResult(
            False,
            "n8n systemic: %d workflows failing repeatedly (%s)"
            % (len(systemic), names),
            [sanitize(n) for n, _ in systemic],
        )
    broken = [(n, c) for n, c in ranked if c >= consecutive_max]
    if broken:
        desc = ", ".join("%s (%d)" % (sanitize(n), c) for n, c in broken)
        return CheckResult(
            False,
            "n8n: %d active workflow(s) failed %d+ consecutive: %s"
            % (len(broken), consecutive_max, desc),
            [sanitize(n) for n, _ in broken],
        )
    return True, "%d active workflow(s) failing (< %d consecutive)" % (
        len(ranked),
        consecutive_max,
    )


def host_packages(
    fetch_ts: float | None,
    unbuilt: list[tuple[dict[str, str], float]],
    now: float,
    max_fetch_age_s: float,
    max_lag_s: float,
    drift: list[tuple[dict[str, str], float]] | None = None,
) -> tuple[bool, str]:
    """Pure: is the host-package builder fetching, and is master getting built?

    `fetch_ts` is `homelab_builder_fetch_timestamp_seconds`. `unbuilt` is every series of
    `homelab_builder_unbuilt_since_timestamp_seconds`, whose value is the committer time of the
    oldest unbuilt first-parent commit, and 0 when the builder has caught up. Its `reason` label
    says why a commit stays unbuilt and its `sha` label names that commit.

    Two arms, either of which pages:

    - The fetch is older than `max_fetch_age_s`, or absent. A dead builder timer, a missing
      token and a fetch that keeps failing all end here, because a failed fetch writes nothing.
    - The oldest unbuilt commit is older than `max_lag_s`. In each of those cases the builder
      runs and exits 0 while no host receives a change, so no unit failure reports it.

    An absent unbuilt-since series pages too: the builder writes both series in one file, so a
    fetch without it is a file the builder did not write. A label-set change can leave two
    unbuilt series for one scrape; the oldest non-zero one is judged. Every message that has a
    series to quote names its `reason` and `sha`.

    `drift` is every `homelab_host_reconcile_drift` series above zero, on any host: the items a
    reconcile arm left alone (docs/deploy/host-packages.md, *Activation, pending state and drift*). It never changes the verdict,
    because drift has no deadline and holding on it would wedge a revert. A non-zero count only
    adds `; drift: <host> <arm>=<n>` to the message, so an operator reading the tile sees it.
    """
    held = sorted(
        (labels["host"], labels["arm"], int(value))
        for labels, value in drift or []
        if value and "host" in labels and "arm" in labels
    )
    note = "; drift: " + ", ".join("%s %s=%d" % entry for entry in held) if held else ""
    nonzero = [(labels, v) for labels, v in unbuilt if v]
    oldest = min(nonzero, key=lambda lv: lv[1]) if nonzero else None
    shown = oldest[0] if oldest else (unbuilt[0][0] if unbuilt else None)
    which = (
        " (reason=%s sha=%s)" % (shown.get("reason", "?"), shown.get("sha", "?"))
        if shown is not None
        else ""
    )
    problems, arms = [], []
    if not fetch_ts:
        problems.append("builder fetch series absent or 0 (timer dead, token missing?)")
        arms.append("fetch series absent")
    elif now - fetch_ts > max_fetch_age_s:
        problems.append(
            "builder last fetched %.0fm ago (> %.0fm)"
            % ((now - fetch_ts) / 60, max_fetch_age_s / 60)
        )
        arms.append("fetch stale")
    if not unbuilt:
        problems.append("builder unbuilt-since series absent")
        arms.append("unbuilt-since series absent")
    elif oldest and now - oldest[1] > max_lag_s:
        problems.append(
            "master unbuilt for %.0fm (> %.0fm)"
            % ((now - oldest[1]) / 60, max_lag_s / 60)
        )
        arms.append("master unbuilt, reason=%s" % oldest[0].get("reason", "?"))
    if problems:
        return CheckResult(False, "%s%s%s" % ("; ".join(problems), which, note), arms)
    if oldest:
        return True, "unbuilt for %.0fm%s%s" % ((now - oldest[1]) / 60, which, note)
    return True, "builder caught up%s%s" % (which, note)


def queue_warnings(
    page: object,
    app_name: str,
    now: datetime | None = None,
    title_hold_grace_h: float = 48.0,
) -> list[tuple[str, str, str]]:
    """Pure: (app_name, title, reason) for each queue item needing an operator's eyes.

    Fed a sonarr/radarr /api/v3/queue payload. trackedDownloadStatus == "warning" is the
    the signal that the *arr blocked the import itself but only flagged the
    queue item, so it keeps seeding with nothing paging. "error" is the harder
    sibling status (upstream enum: ok/warning/error) — at least as actionable. trackedDownloadState == "importBlocked" is the harder-blocked sibling state,
    "importFailed" its attempted-and-failed counterpart (both from the upstream
    TrackedDownloadState enum); "importPending" WITH statusMessages covers the case where
    the block reason shows up under the pending state instead. Plain "importPending" with
    no messages is the ordinary just-finished-download queue waiting its turn — not a
    problem, so it's left alone.

    An item carrying only `bridge.common.SELF_CLEARING_TITLE_HOLDS` is held for
    `title_hold_grace_h` instead of flagged.
    "Episode has a TBA title and recently aired" is a hold Sonarr applies and releases on
    its own, so a page for it names no action. The grace is 48h and not 24h
    because 48h is upstream's OWN window: EpisodeTitleSpecification skips the check once
    `airDateUtc` is more than 48 hours old, so a hold still on the item after that can no longer
    be the title rule and IS stuck. `added` is the clock (it is at or after the air date, so the
    grace measured from it is never shorter than upstream's), and an item with no parsable
    `added` is flagged rather than held — a missing timestamp must not buy an item silence.

    The hold is narrow in three further ways. It needs EVERY reason on the item to be a
    self-clearing one, so a TBA message arriving beside a Custom Format rejection still pages.
    It covers `importBlocked`, the state Sonarr 4 files the hold under, but never `importFailed`,
    which the title rule does not produce. It never applies to `trackedDownloadStatus == "error"`. The four remaining
    episodes in that 14-day window were "Not a Custom Format upgrade for existing episode
    file(s)" and keep paging.

    Raises:
      ValueError: The reply is not a full page, so an item needing review could be missing.
    """
    now = now or datetime.now(timezone.utc)
    offenders = []
    for item in full_records(page, "%s's queue" % app_name):
        status = item.get("trackedDownloadStatus")
        state = item.get("trackedDownloadState")
        messages = item.get("statusMessages") or []
        flagged = (
            status in ("warning", "error")
            or state in ("importBlocked", "importFailed")
            or (state == "importPending" and messages)
        )
        if not flagged:
            continue
        title = item.get("title") or "?"
        reasons = [m for sm in messages for m in sm.get("messages", [])]
        if _within_title_hold_grace(
            item, status, state, reasons, now, title_hold_grace_h
        ):
            continue
        reason = "; ".join(reasons) or status or state or "warning"
        offenders.append((app_name, title, reason))
    return offenders


def _within_title_hold_grace(
    item: dict,
    status: str | None,
    state: str | None,
    reasons: list[str],
    now: datetime,
    grace_h: float,
) -> bool:
    """Is this item ONLY on Sonarr's self-clearing title hold, and young enough to wait?

    Every gate here fails toward flagging, which is the direction that keeps a real fault
    visible: no reasons, a reason outside the self-clearing holds, an `importFailed` state or
    `error` status, a missing or unparsable `added`, or an item past the grace all return False.
    """
    if not only_title_holds(reasons):
        return False
    if status == "error" or state == "importFailed":
        return False
    added = item.get("added")
    if not added:
        return False
    try:
        stamp = datetime.fromisoformat(str(added))
    except ValueError:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return (now - stamp).total_seconds() / 3600 < grace_h


def indexers_down(
    status_json: list | None,
    name_by_id: dict[int, str],
    now: datetime,
    min_down_min: float,
    ignore: Collection[str] | None = None,
) -> list[tuple[str, float]]:
    """Pure: (name, minutes_down) for each Prowlarr indexer failing >= min_down_min minutes.

    Fed /api/v1/indexerstatus (a list of {indexerId, initialFailure, disabledTill, ...}) and an
    indexerId->name map from /api/v1/indexer. An indexer is listed in indexerstatus only while
    Prowlarr has it disabled due to failures; initialFailure is when the CURRENT failure run
    started, so (now - initialFailure) is the outage duration — a flap that recovers before the
    threshold drops out of the list and never qualifies. A null/absent/unparseable initialFailure
    is skipped (treated as just-started) rather than crashing the whole check. `ignore` is an
    iterable of indexer names (matched case-insensitively) that are never flagged — for
    chronically-flaky public trackers (see PROWLARR_INDEXER_IGNORE). Sorted worst-first so the
    longest outage leads the alert msg.
    """
    cutoff_s = min_down_min * 60
    ignored = {n.strip().lower() for n in (ignore or ()) if n.strip()}
    offenders = []
    for s in status_json or []:
        init = s.get("initialFailure")
        if not init:
            continue
        try:
            age_s = (now - datetime.fromisoformat(init)).total_seconds()
        except ValueError, TypeError:
            continue
        if age_s >= cutoff_s:
            iid = s.get("indexerId")
            name = name_by_id.get(iid) or "indexer %s" % iid
            if name.strip().lower() in ignored:
                continue
            offenders.append((name, age_s / 60.0))
    offenders.sort(key=lambda nm: -nm[1])
    return offenders


def ha_heartbeat_fresh(
    state: dict | None, max_age_s: float, now: datetime | None = None
) -> tuple[bool, str]:
    """`state` is HA's /api/states/input_datetime.ha_heartbeat payload.

    Its last_changed advances every minute only while HA's automation scheduler runs the
    heartbeat automation, so a stale (or missing) last_changed means HA is wedged or the
    automation never resumed after a restart — invisible to the HTTP healthcheck.
    """
    now = now or datetime.now(timezone.utc)
    lc = (state or {}).get("last_changed")
    if not lc:
        return False, "no heartbeat state (entity missing or never set)"
    age = (now - datetime.fromisoformat(lc)).total_seconds()
    if age > max_age_s:
        return False, "stale — automations last ran %.0fs ago (> %gs)" % (
            age,
            max_age_s,
        )
    return True, "fresh — automations ran %.0fs ago" % age


def ha_ban_verdict(banned_count: float | None, window: str) -> tuple[bool, str]:
    """Decide the ip_ban arm from the "Banned IP" line count over `window` (None = no series).

    None and 0 are the SAME healthy answer here, unlike a ruler's absent_over_time,
    where a silent stream is itself the fault: HA logs nothing when it bans nobody, so an empty
    vector is what a healthy cluster looks like.
    """
    if not banned_count:
        return True, "no ip_ban events in %s" % window
    return False, (
        "HA ip_ban fired %d time(s) in %s — an internal source IP is likely banned and is now "
        "getting 403s; check the pod log for the address and delete its line from "
        "/config/ip_bans.yaml to clear" % (int(banned_count), window)
    )


def maintainerr_window_s(uptime_s: float, window_s: float, grace_s: float) -> float:
    """How far back to count Maintainerr's errors, so its boot race is never inside the window.

    Past grace the slice is capped at `uptime - grace`, the moment the race is over, so a
    Maintainerr that restarted 20 minutes ago does not carry its startup errors for 12 hours.
    """
    return min(window_s, uptime_s - grace_s)


def maintainerr_errors(
    count: float | None, uptime_s: float | None, window_s: float, grace_s: float
) -> tuple[bool, str]:
    """Decide Maintainerr's health from its post-startup error count.

    After a node reboot Maintainerr can boot before Jellyfin and the *arrs answer, and logs the
    failed reads at ERROR as it would a real failure, so the two are told apart by time alone.

    Args:
      count: matching log lines in the window, or None when Loki holds none.
      uptime_s: seconds since the running container started, or None with no running pod. That
        reads as up: the Workload Health rules own a Maintainerr that is not running.
      window_s: the longest slice counted.
      grace_s: seconds after a container start in which errors do not count.
    """
    if uptime_s is None:
        return True, "no running maintainerr pod, error check skipped"
    if uptime_s <= grace_s:
        return True, "startup grace, up %.0fs (<= %.0fs)" % (uptime_s, grace_s)
    n = int(count or 0)
    if n:
        return False, (
            "%d maintainerr error(s) in the last %.0fm; see "
            "`kubectl -n homelab logs deploy/maintainerr`"
            % (n, maintainerr_window_s(uptime_s, window_s, grace_s) / 60.0)
        )
    return True, "no maintainerr errors (up %.1fh)" % (uptime_s / 3600.0)
