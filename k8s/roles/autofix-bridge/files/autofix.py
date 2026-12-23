#!/usr/bin/env python3
"""autofix-bridge — auto-remediation sidecar for Sonarr, Radarr and Lidarr queues.

The mutating twin of the read-only monitor-bridge. Each cycle it polls Sonarr's and Radarr's
own /api/v3/queue, classifies items as auto-block candidates (the narrow hard-bad +
malware-signature classes), tracks a consecutive-cycle streak in-process for a grace period,
caps the per-cycle blast radius, then — unless DRY_RUN — DELETEs the item with blocklist=true
(removes from client + blocklists the release) and fires a series/movie re-search so the *arr
grabs a clean replacement. The Lidarr actuator (`lidarr_stalls.py`) does the same for a music
torrent qBittorrent reports dead, on its own streaks (`run_lidarr`), and `lidarr_backlog.py`
searches Lidarr's indexers for a few missing albums every few hours (`run_backlog`), and
`lidarr_imports.py` imports or blocklists Lidarr's failed imports (`run_imports`). Health -> the `homelab_check_*` gauges Prometheus scrapes; each
action -> the *arr Discord webhook. Stdlib only (python:3.15-alpine); config is env-driven so this stays testable.

Fake-remux detection moved OUT of this sidecar (2026-07-17) to the host-plane fake_remux_scan.py:
it needs ffprobe, which this zero-privilege container (cap_drop ALL, no docker) can't run. See the
role CLAUDE.md.

Design: docs/monitoring/alerting/autofix-bridge-actuators.md (the disk-autoprune actuator).

Usage:

    python /app/autofix.py [--once]

The deployment runs it as the container command with no arguments, and it loops forever.
`--once` runs a single cycle and exits. `-h` and `--help` print this text and exit 0.

Environment (all optional; builder.py:deployment sets them, the credentials from the role's render_secrets):

    INTERVAL                   seconds between cycles (default 300)
    DRY_RUN                    true unless set to 0, false or no (default true)
    GRACE_CYCLES               consecutive cycles an item must stay bad (default 3)
    MAX_ACTIONS_PER_CYCLE      per-cycle cap on actions (default 5)
    SONARR_URL, SONARR_API_KEY, RADARR_URL, RADARR_API_KEY   the *arr endpoints
    LIDARR_URL, LIDARR_API_KEY, QBT_URL, QBT_API_KEY         the Lidarr actuators' endpoints;
                              an empty key turns the actuators that use it off
    BACKLOG_INTERVAL          seconds between Lidarr backlog searches (default 21600)
    BACKLOG_BATCH             missing albums per backlog search; 0 turns it off (default 10)
    ARR_DISCORD_WEBHOOK_URL    Discord webhook for each action
    HEARTBEAT_FILE            file touched after every cycle (default /tmp/heartbeat)
    CHECK_EXPORTER_PORT       port that serves the cycle's verdict as `homelab_check_*` gauges
                              on /metrics (default 0: none; `--once` never serves)
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass

import bridge.common
import lidarr_backlog
import lidarr_imports
import lidarr_stalls
from lib import check_exporter
from bridge.common import HTTP_TIMEOUT, _env, clamp_discord, only_title_holds, sanitize

INTERVAL = int(_env("INTERVAL", "300"))
HEARTBEAT_FILE = _env("HEARTBEAT_FILE", "/tmp/heartbeat")
# Unset or 0 serves nothing.
CHECK_EXPORTER_PORT = int(_env("CHECK_EXPORTER_PORT", "0"))
CHECK = "arr-autoblock"

SONARR_URL = _env("SONARR_URL", "http://sonarr:8989").rstrip("/")
SONARR_API_KEY = _env("SONARR_API_KEY", "")
RADARR_URL = _env("RADARR_URL", "http://radarr:7878").rstrip("/")
RADARR_API_KEY = _env("RADARR_API_KEY", "")
LIDARR_URL = _env("LIDARR_URL", "http://lidarr:8686").rstrip("/")
LIDARR_API_KEY = _env("LIDARR_API_KEY", "")
QBT_URL = _env("QBT_URL", "http://qbittorrent:8080").rstrip("/")
QBT_API_KEY = _env("QBT_API_KEY", "")
BACKLOG_INTERVAL = int(_env("BACKLOG_INTERVAL", "21600"))
BACKLOG_BATCH = int(_env("BACKLOG_BATCH", "10"))


def _dry_run_enabled(val: object) -> bool:
    """Fail-safe dry-run: enabled UNLESS explicitly disabled (0/false/no)."""
    return str(val).strip().lower() not in ("0", "false", "no")


DISCORD_WEBHOOK_URL = _env("ARR_DISCORD_WEBHOOK_URL", "")
DRY_RUN = _dry_run_enabled(_env("DRY_RUN", "true"))
GRACE_CYCLES = int(_env("GRACE_CYCLES", "3"))
MAX_ACTIONS_PER_CYCLE = int(_env("MAX_ACTIONS_PER_CYCLE", "5"))
DANGEROUS_MSG_PATTERNS = [
    p.strip().lower()
    for p in _env(
        "DANGEROUS_MSG_PATTERNS",
        "executable file with extension,potentially dangerous,sample",
    ).split(",")
    if p.strip()
]
HARD_BAD_STATUS = frozenset({"error"})
HARD_BAD_STATE = frozenset({"importBlocked", "importFailed"})


def _opt_str(record: dict[str, object], name: str) -> str | None:
    """`record[name]` as a string, None when absent or null; raises ValueError on another type."""
    value = record.get(name)
    if value is None or isinstance(value, str):
        return value
    raise ValueError("queue record %s is %r, not a string" % (name, value))


def _opt_int(record: dict[str, object], name: str) -> int | None:
    """`record[name]` as an int, None when absent or null; raises ValueError on another type."""
    value = record.get(name)
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise ValueError("queue record %s is %r, not an integer" % (name, value))


def _messages(record: dict[str, object]) -> tuple[str, ...]:
    """Every statusMessages[].messages string, flattened in order."""
    status_messages = record.get("statusMessages") or []
    if not isinstance(status_messages, list):
        raise ValueError("queue record statusMessages is not a list")
    out: list[str] = []
    for sm in status_messages:
        if not isinstance(sm, dict):
            raise ValueError("queue record statusMessage is not an object")
        texts = sm.get("messages") or []
        if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
            raise ValueError("queue record statusMessage messages are not strings")
        out.extend(texts)
    return tuple(out)


@dataclass(frozen=True)
class QueueItem:
    """One *arr /api/v3/queue record, holding only the fields the decisions read.

    Attributes:
        id: the queue id the DELETE names.
        download_id: the download-client hash, when the client reported one.
        title: the release title, "?" when the record carries none.
        status: trackedDownloadStatus.
        state: trackedDownloadState.
        messages: every statusMessages[].messages string, flattened in order.
        series_id: Sonarr's seriesId, when set.
        movie_id: Radarr's movieId, when set.
    """

    id: int
    download_id: str | None
    title: str
    status: str | None
    state: str | None
    messages: tuple[str, ...]
    series_id: int | None
    movie_id: int | None

    @classmethod
    def from_record(cls, record: object) -> "QueueItem":
        """Parses one queue record; raises ValueError on a shape the *arr API never sends.

        `run_once` parses every record before it decides on any, so one malformed record
        fails the cycle and the loop acts on nothing that cycle.
        """
        if not isinstance(record, dict):
            raise ValueError(
                "queue record is a %s, not an object" % type(record).__name__
            )
        qid = _opt_int(record, "id")
        if qid is None:
            raise ValueError("queue record has no id")
        return cls(
            id=qid,
            download_id=_opt_str(record, "downloadId"),
            title=_opt_str(record, "title") or "?",
            status=_opt_str(record, "trackedDownloadStatus"),
            state=_opt_str(record, "trackedDownloadState"),
            messages=_messages(record),
            series_id=_opt_int(record, "seriesId"),
            movie_id=_opt_int(record, "movieId"),
        )


# pure decision core


def dangerous(messages: Iterable[str], patterns: list[str]) -> bool:
    """True if any statusMessage matches a known-dangerous substring (case-insensitive)."""
    low = [m.lower() for m in messages]
    pats = [p.lower() for p in patterns]
    return any(p in m for p in pats for m in low)


def is_candidate(item: QueueItem, patterns: list[str]) -> bool:
    """Returns whether a queue item is an auto-block candidate (hard-bad or malware-signature).

    - malware-signature (warning + dangerous statusMessage) -> candidate.
    - import-step failure (trackedDownloadState in importBlocked/importFailed) -> candidate.
    - bare error (trackedDownloadStatus=='error') -> candidate. At the pinned Sonarr
      4.0.19.2979 / Radarr 6.3.0.10514 only RejectedImportService writes this status (a
      dangerous or executable file), so no outage exemption is needed: a download-client
      outage empties the queue for that client instead of flipping its items to error. There
      is no CLIENT_ERROR_PATTERNS exemption, because none of its phrases is a string either
      app writes into errorMessage. A future *arr bump re-opens the question: re-check that
      no outage phrase reaches errorMessage at the new tag.
    - an importBlocked item whose every message is a self-clearing title hold
      (`bridge.common.only_title_holds`) -> not a candidate. Sonarr releases the hold itself,
      and blocklisting it only grabs another release of the same episode into the same hold.
    - everything else (transient warning, plain importPending) -> not a candidate (fails SAFE).
    """
    if item.status == "warning" and dangerous(item.messages, patterns):
        return True
    if item.status in HARD_BAD_STATUS:
        return True
    if item.state == "importBlocked" and only_title_holds(item.messages):
        return False
    if item.state in HARD_BAD_STATE:
        return True
    return False


def item_key(app_name: str, item: QueueItem) -> str:
    """Stable identity across cycles: the download-client hash, falling back to the queue id.

    App-scoped (prefixed with `app_name`) because Sonarr and Radarr number their queue `id`s
    independently — without the prefix, two unrelated items (one per app) that both lack
    `downloadId` would collide on the same fallback key and share a streak.

    Branch-tagged (`dl:`/`id:`) because a `downloadId` and a queue `id` share the same value
    space (a string hash today, but nothing stops a numeric-string `downloadId` from a future
    Usenet client like NZBGet from colliding with another item's integer `id` fallback) —
    the tag keeps the two branches from ever aliasing to the same key.
    """
    if item.download_id:
        return "%s:dl:%s" % (app_name, item.download_id)
    return "%s:id:%s" % (app_name, item.id)


def item_reason(item: QueueItem) -> str:
    """Human reason for the action log: the statusMessages, else the status/state."""
    return "; ".join(item.messages) or item.status or item.state or "warning"


def grace_met(
    candidate_keys: set[str], streaks: dict[str, int], grace: int
) -> list[str]:
    """Advances the streaks by one cycle and returns the sorted keys whose streak reached `grace`.

    MUTATES `streaks`: each key that is a candidate this cycle gains one, and a key that is no
    longer a candidate is dropped, so its streak restarts from 0.
    """
    for k in list(streaks):
        if k not in candidate_keys:
            del streaks[k]
    for k in candidate_keys:
        streaks[k] = streaks.get(k, 0) + 1
    return sorted(k for k, n in streaks.items() if n >= grace)


def eligible(
    candidate_keys: set[str], streaks: dict[str, int], grace: int, max_actions: int
) -> tuple[list[str], list[str]]:
    """Pure grace + blast-radius decision. MUTATES `streaks` in place (`grace_met`).

    Returns (to_act, held): the sorted grace-met keys to act on, OR — when more than
    max_actions are grace-met at once (a systemic mass-flag) — ([], all grace-met keys),
    so the loop acts on NONE and alerts instead.
    """
    met = grace_met(candidate_keys, streaks, grace)
    if len(met) > max_actions:
        return [], met
    return met, []


def search_command(app_name: str, item: QueueItem) -> dict[str, object] | None:
    """The /api/v3/command body to re-search the series/movie of a queue item, or None.

    Series/movie granularity (robust for season packs — a queue record's episodeId may not
    represent every episode in a stuck pack; the *arr only grabs genuine gaps).
    """
    if app_name == "Sonarr":
        if item.series_id:
            return {"name": "SeriesSearch", "seriesId": item.series_id}
    elif app_name == "Radarr":
        if item.movie_id:
            return {"name": "MoviesSearch", "movieIds": [item.movie_id]}
    return None


def format_action(
    dry_run: bool, app_name: str, title: str, reason: str, streak: int, grace: int
) -> str:
    """Formats one action-log / Discord line for an autoblock decision.

    Args:
        dry_run: Whether the action was simulated rather than applied.
        app_name: The *arr instance name (Sonarr/Radarr).
        title: The release title, sanitized before formatting.
        reason: The human reason for the action, sanitized before formatting.
        streak: The item's current consecutive-cycle streak.
        grace: The configured grace-cycle threshold.

    Returns:
        A one-line human-readable summary of the action.
    """
    verb = "WOULD blocklist" if dry_run else "Blocklisted + re-searched"
    return "%s [%s] %s — %s (%d/%d)" % (
        verb,
        app_name,
        sanitize(title),
        sanitize(reason),
        streak,
        grace,
    )


HOLD_TITLES_SHOWN = 3


def format_hold(held: list[tuple[str, str]], cap: int) -> str:
    """Formats the alert for a cycle that holds every grace-met item because more than `cap` met.

    Args:
        held: (app_name, title) pairs for the held items, in key order.
        cap: MAX_ACTIONS_PER_CYCLE.

    Returns:
        One line naming the held count per app and the first HOLD_TITLES_SHOWN titles.
    """
    per_app = {}
    for app_name, _title in held:
        per_app[app_name] = per_app.get(app_name, 0) + 1
    apps = ", ".join("%s %d" % (a, n) for a, n in sorted(per_app.items()))
    shown = "; ".join("[%s] %s" % (a, sanitize(t)) for a, t in held[:HOLD_TITLES_SHOWN])
    more = len(held) - HOLD_TITLES_SHOWN
    if more > 0:
        shown += "; and %d more" % more
    return (
        "Holding %d eligible queue items (%s), over the %d/cycle cap, so acting on none. "
        "Investigate: %s" % (len(held), apps, cap, shown)
    )


class CycleState:
    """What the loop carries from one cycle to the next, in process only.

    Attributes:
        streaks: item_key -> consecutive cycles the item has been a candidate.
        lidarr_streaks: the same for the Lidarr actuator, which no Sonarr or Radarr hold stops.
        posted_hold: the held item keys the last hold alert named. A cycle that holds nothing
          empties it, so a hold that recurs alerts again.
        backlog_after: epoch seconds before which this process sends no backlog search, even
          if Lidarr's search times have not moved.
        import_streaks: the same as `streaks`, for Lidarr's failed imports.
        import_turns: item_key -> its place in the order of Lidarr's errors on failed imports,
          higher for a later error and 0 when the last attempt met none.
    """

    def __init__(self, streaks: dict[str, int] | None = None) -> None:
        self.streaks = {} if streaks is None else streaks
        self.lidarr_streaks: dict[str, int] = {}
        self.posted_hold: frozenset[str] = frozenset()
        self.backlog_after = 0.0
        self.import_streaks: dict[str, int] = {}
        self.import_turns: dict[str, int] = {}

    def hold_changed(self, held: Iterable[str]) -> bool:
        """Records `held` as this cycle's held keys; True when they differ from the last cycle's."""
        held_keys = frozenset(held)
        changed = held_keys != self.posted_hold
        self.posted_hold = held_keys
        return changed


# I/O
def _request(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: dict | None = None,
    timeout: float = HTTP_TIMEOUT,
) -> object:
    """One HTTP call. Always sends a User-Agent (Discord Cloudflare 1010-403s without one)."""
    hdrs = {"User-Agent": "autofix-bridge"}
    if headers:
        hdrs.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, headers=hdrs, data=body, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None


def post_discord(msg: str) -> bool:
    """Posts `msg` to the *arr Discord webhook; True when it was delivered. Never raises."""
    if not DISCORD_WEBHOOK_URL:
        bridge.common.log("WARN: no Discord webhook set; skipping report:", msg)
        return False
    try:
        # Discord rejects a message over 2000 characters, which would lose the whole report.
        _request(
            DISCORD_WEBHOOK_URL, method="POST", data={"content": clamp_discord(msg)}
        )
    except Exception as e:  # best-effort report; never crash the loop
        bridge.common.log("discord post failed (%s):" % msg, e)
        return False
    return True


@dataclass(frozen=True)
class LidarrActuator:
    """Where the Lidarr actuator reads and writes, and where its reports go.

    Attributes:
        lidarr: Lidarr's (base URL, API key).
        qbt: qBittorrent's (base URL, WebUI API key).
        dry_run: report what it would remove and remove nothing.
        post: delivers one report; a test passes a recorder.
    """

    lidarr: tuple[str, str] = (LIDARR_URL, LIDARR_API_KEY)
    qbt: tuple[str, str] = (QBT_URL, QBT_API_KEY)
    dry_run: bool = DRY_RUN
    post: Callable[[str], object] = post_discord

    @property
    def enabled(self) -> bool:
        """Whether both keys are set; an empty one turns this actuator off alone."""
        return bool(self.lidarr[1] and self.qbt[1])


@dataclass(frozen=True)
class BacklogActuator:
    """Where the Lidarr backlog search reads and writes, how often it runs and how much it asks.

    Attributes:
        lidarr: Lidarr's (base URL, API key).
        interval: Seconds between searches, measured from Lidarr's latest album search.
        batch: Missing albums per search; 0 turns the actuator off.
        dry_run: report what it would search and search nothing.
        post: delivers one report; a test passes a recorder.
    """

    lidarr: tuple[str, str] = (LIDARR_URL, LIDARR_API_KEY)
    interval: int = BACKLOG_INTERVAL
    batch: int = BACKLOG_BATCH
    dry_run: bool = DRY_RUN
    post: Callable[[str], object] = post_discord

    @property
    def enabled(self) -> bool:
        """Whether the Lidarr key is set and the batch is above 0."""
        return bool(self.lidarr[1]) and self.batch > 0


@dataclass(frozen=True)
class ImportsActuator:
    """Where the Lidarr failed-import actuator reads and writes, and where its reports go.

    Attributes:
        lidarr: Lidarr's (base URL, API key).
        dry_run: report what it would import or blocklist and change nothing.
        post: delivers one report; a test passes a recorder.
        request: makes one HTTP call to Lidarr; a test passes one that fails.
    """

    lidarr: tuple[str, str] = (LIDARR_URL, LIDARR_API_KEY)
    dry_run: bool = DRY_RUN
    post: Callable[[str], object] = post_discord
    request: lidarr_imports.Request = _request

    @property
    def enabled(self) -> bool:
        """Whether the Lidarr key is set."""
        return bool(self.lidarr[1])


def run_once(
    state: CycleState,
    lidarr: LidarrActuator = LidarrActuator(),
    backlog: BacklogActuator = BacklogActuator(),
    imports: ImportsActuator = ImportsActuator(),
) -> tuple[bool, str]:
    """One cycle of every actuator over `state`, the `CycleState` the loop carries between cycles.

    Returns (ok, msg) for the cycle's verdict: the Sonarr and Radarr verdict, with each enabled
    Lidarr actuator's appended. Each actuator's exception becomes its own DOWN
    (`cycle_verdict`), so one app's outage neither skips nor hides another actuator.
    """
    ok, msg = cycle_verdict(state, run_arr_queues)
    if lidarr.enabled:
        lidarr_ok, lidarr_msg = cycle_verdict(
            state, lambda s: (True, run_lidarr(s, time.time(), lidarr))
        )
        ok, msg = ok and lidarr_ok, "%s; %s" % (msg, lidarr_msg)
    if backlog.enabled:
        backlog_ok, backlog_msg = cycle_verdict(
            state, lambda s: (True, run_backlog(s, time.time(), backlog))
        )
        ok, msg = ok and backlog_ok, "%s; %s" % (msg, backlog_msg)
    if imports.enabled:
        imports_ok, imports_msg = cycle_verdict(
            state, lambda s: run_imports(s, imports)
        )
        ok, msg = ok and imports_ok, "%s; %s" % (msg, imports_msg)
    return ok, msg


def run_imports(state: CycleState, actuator: ImportsActuator) -> tuple[bool, str]:
    """One failed-import cycle: imports, blocklists or dismisses the grace-met items, up to the cap.

    An item Lidarr answers with an HTTP error or a timeout is left for a later cycle, and the
    items after it are still handled. It counts toward the cap, which bounds the time a cycle
    waits on timeouts. The next cycles take it after every item that failed longer ago or not at
    all, so items that keep failing never crowd out the rest.

    Returns (ok, summary clause) for the cycle, not ok when an item failed; the clause names
    each one. Raises on an unreachable Lidarr, which cycle_verdict() converts to a descriptive
    `down`.
    """
    failed = lidarr_imports.scan(actuator.request, actuator.lidarr)
    met = set(grace_met({f.key for f in failed}, state.import_streaks, GRACE_CYCLES))
    turns = {f.key: state.import_turns.get(f.key, 0) for f in failed if f.key in met}
    state.import_turns = turns
    # DECIDED: failed imports drain up to the cap like dead torrents, because neither clears itself.
    due = sorted((f for f in failed if f.key in met), key=lambda f: turns[f.key])
    done = dict.fromkeys(lidarr_imports.VERBS, 0)
    errors = []
    for item in due[:MAX_ACTIONS_PER_CYCLE]:
        try:
            decision = lidarr_imports.plan(actuator.request, actuator.lidarr, item)
            streak = state.import_streaks[item.key]
            report = decision.report(actuator.dry_run, streak, GRACE_CYCLES)
            if not actuator.dry_run:
                lidarr_imports.carry_out(actuator.request, actuator.lidarr, decision)
        except (urllib.error.HTTPError, TimeoutError) as e:
            if isinstance(e, urllib.error.HTTPError):
                e.close()
            errors.append("%s: %s" % (sanitize(item.title), e))
            turns[item.key] = max(turns.values()) + 1
            continue
        turns[item.key] = 0
        if not actuator.dry_run and decision.action == lidarr_imports.IMPORT:
            # The command runs asynchronously, so the item restarts its grace; if it still
            # shows as failed then, Lidarr's history decides between dismiss and blocklist.
            del state.import_streaks[item.key]
        done[decision.action] += 1
        bridge.common.log(report)
        actuator.post(report)
    summary = "imports %d failed, %s" % (
        len(failed),
        ", ".join("%d %s" % (n, action) for action, n in done.items()),
    )
    return not errors, "; ".join([summary, *errors])


def run_backlog(state: CycleState, now: float, actuator: BacklogActuator) -> str:
    """One backlog cycle: searches the next batch of missing albums once the interval is up.

    Returns the cycle's summary clause. Raises on an unreachable Lidarr or a failed search,
    which cycle_verdict() converts to a descriptive `down`.
    """
    if now < state.backlog_after:
        return "backlog next in %dm" % ((state.backlog_after - now) // 60)
    chosen = lidarr_backlog.pick(
        _request, actuator.lidarr, now, actuator.interval, actuator.batch
    )
    if not chosen.albums:
        return chosen.summary(now)
    if not actuator.dry_run:
        lidarr_backlog.search(_request, actuator.lidarr, chosen.albums)
    state.backlog_after = now + actuator.interval
    report = "%s [%s] %d of %d missing albums: %s" % (
        "WOULD search" if actuator.dry_run else "Searched",
        lidarr_backlog.APP,
        len(chosen.albums),
        chosen.missing,
        "; ".join(a.name for a in chosen.albums),
    )
    bridge.common.log(report)
    actuator.post(report)
    return chosen.summary(now)


def run_lidarr(state: CycleState, now: float, actuator: LidarrActuator) -> str:
    """One Lidarr cycle: removes the grace-met dead torrents, longest idle first, up to the cap.

    Returns the cycle's summary clause. Raises on an unreachable app or a failed removal, which
    cycle_verdict() converts to a descriptive `down`. A DHT refusal is no failure: it names
    nothing dead, so every Lidarr streak restarts.
    """
    found = lidarr_stalls.scan(_request, actuator.lidarr, actuator.qbt, now)
    met = set(
        grace_met({r.key for r in found.dead}, state.lidarr_streaks, GRACE_CYCLES)
    )
    # DECIDED: Lidarr drains up to the cap each cycle instead of holding every item over it.
    # A dead torrent never clears itself, so a hold would never release, and the DHT refusal
    # is this actuator's check for a systemic cause.
    due = [r for r in found.dead if r.key in met][:MAX_ACTIONS_PER_CYCLE]
    for record in due:
        if not actuator.dry_run:
            lidarr_stalls.remove(_request, actuator.lidarr, record.queue_id)
        report = format_action(
            actuator.dry_run,
            lidarr_stalls.APP,
            record.torrent.name,
            record.reason(now),
            state.lidarr_streaks[record.key],
            GRACE_CYCLES,
        )
        bridge.common.log(report)
        actuator.post(report)
    verb = "would remove" if actuator.dry_run else "removed"
    return "%s, %s %d" % (found.summary(), verb, len(due))


def run_arr_queues(state: CycleState) -> tuple[bool, str]:
    """One Sonarr and Radarr poll+decide+act cycle over `state`.

    A held set posts to Discord once delivered, and again only when its membership changes.

    Returns (ok, msg) for the cycle's verdict. Raises on an unreachable *arr / failed mutation, which
    cycle_verdict() converts to a descriptive `down`.
    """
    apps = [
        (
            "Sonarr",
            SONARR_URL,
            SONARR_URL + "/api/v3/queue?includeUnknownSeriesItems=true&pageSize=250",
            SONARR_API_KEY,
        ),
        (
            "Radarr",
            RADARR_URL,
            RADARR_URL + "/api/v3/queue?includeUnknownMovieItems=true&pageSize=250",
            RADARR_API_KEY,
        ),
    ]
    configured = [a for a in apps if a[3]]
    if not configured:
        return True, "arr auto-block disabled (no API keys)"

    candidates = {}  # item_key -> (app_name, base, key, item)
    for app_name, base, url, key in configured:
        data = _request(url, headers={"X-Api-Key": key})
        if not isinstance(data, dict):
            raise ValueError("%s queue returned no JSON object" % app_name)
        records = data.get("records", [])
        if not isinstance(records, list):
            raise ValueError("%s queue records is not a list" % app_name)
        for item in [QueueItem.from_record(r) for r in records]:
            if is_candidate(item, DANGEROUS_MSG_PATTERNS):
                candidates[item_key(app_name, item)] = (app_name, base, key, item)

    to_act, held = eligible(
        set(candidates), state.streaks, GRACE_CYCLES, MAX_ACTIONS_PER_CYCLE
    )
    if held:
        msg = format_hold(
            [(candidates[k][0], candidates[k][3].title) for k in held],
            MAX_ACTIONS_PER_CYCLE,
        )
        if state.hold_changed(held) and not post_discord(msg):
            state.hold_changed(())
        return False, msg
    state.hold_changed(())

    acted = 0
    for k in to_act:
        app_name, base, key, item = candidates[k]
        streak = state.streaks.get(k, GRACE_CYCLES)
        if not DRY_RUN:
            # Mutate FIRST: a raising DELETE/search must propagate (cycle_verdict records `down`)
            # before a false "Blocklisted" report reaches Discord.
            _request(
                "%s/api/v3/queue/%s?removeFromClient=true&blocklist=true"
                % (base, item.id),
                method="DELETE",
                headers={"X-Api-Key": key},
            )
            cmd = search_command(app_name, item)
            if cmd:
                _request(
                    base + "/api/v3/command",
                    method="POST",
                    headers={"X-Api-Key": key},
                    data=cmd,
                )
        report = format_action(
            DRY_RUN,
            app_name,
            item.title,
            item_reason(item),
            streak,
            GRACE_CYCLES,
        )
        bridge.common.log(report)
        post_discord(report)
        acted += 1

    if acted:
        verb = "would act on" if DRY_RUN else "acted on"
        return True, "%s %d queue item(s)" % (verb, acted)
    return True, "queue clean (%s)" % ", ".join(a[0] for a in configured)


def start_exporter(
    port: int,
    interval: int,
    factory: Callable[
        [dict[str, int]], check_exporter.Exposition
    ] = check_exporter.Exposition,
) -> check_exporter.Exposition | None:
    """Starts the check exporter on `port` and returns it, or returns None when `port` is 0.

    The one `check` is covered by a deadline of `check_exporter.DEADLINE_PERIODS` intervals.
    `factory` is the exposition class; a test passes a recorder so no port is bound.
    """
    if not port:
        return None
    exposition = factory({CHECK: check_exporter.DEADLINE_PERIODS * interval})
    exposition.serve(port)
    return exposition


def cycle_verdict(
    state: CycleState, run: Callable[[CycleState], tuple[bool, str]] | None = None
) -> tuple[bool, str]:
    """Returns `(ok, msg)` for one cycle; a cycle that raises is a DOWN naming the error.

    An unreachable *arr or a failed mutation must not kill the loop. `run` defaults to
    `run_once`; a test passes a stub.
    """
    try:
        return (run or run_once)(state)
    except Exception as e:
        return False, "autofix-bridge error: %s" % e


def report_cycle(
    exposition: check_exporter.Exposition | None, ok: bool, msg: str
) -> None:
    """Logs a cycle's verdict and records it to the exporter, which `--once` never starts."""
    bridge.common.log("OK  " if ok else "DOWN", msg)
    if exposition:
        exposition.record(CHECK, ok, time.time())


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parses the bridge's flags, exiting non-zero on an unknown one."""
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").strip().split("\n\n")[0], allow_abbrev=False
    )
    parser.add_argument(
        "--once", action="store_true", help="run a single cycle and exit"
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> None:
    """Runs the poll+decide+act loop, reporting each cycle's verdict.

    Loops forever at INTERVAL seconds unless invoked with --once, in which case it runs a
    single cycle and returns. A cycle's own exception is caught, logged, and recorded as a
    DOWN verdict rather than allowed to kill the loop. Each verdict reaches the exporter
    (`report_cycle`), which `--once` never starts.
    """
    once = parse_args(argv).once
    state = CycleState()
    exposition = None if once else start_exporter(CHECK_EXPORTER_PORT, INTERVAL)
    bridge.common.log(
        "autofix-bridge starting (interval=%ss, dry_run=%s, once=%s)"
        % (INTERVAL, DRY_RUN, once)
    )
    while True:
        ok, msg = cycle_verdict(state)
        report_cycle(exposition, ok, msg)
        bridge.common.touch_heartbeat(HEARTBEAT_FILE)

        if once:
            break
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main(sys.argv[1:])
