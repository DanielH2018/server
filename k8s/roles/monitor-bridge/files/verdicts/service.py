"""The n8n verdicts for check.py.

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

from datetime import datetime, timedelta, timezone

from bridge.common import sanitize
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
