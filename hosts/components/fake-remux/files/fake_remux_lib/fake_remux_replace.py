"""fake-remux reconciler — the I/O shell for fake_remux_replace_logic.py's pure state machine.

Where fake_remux_scan.py flags+deletes a mislabeled remux, this cron closes the loop: it searches
for a clean replacement, grabs it, waits for the download, ffprobes it the same way the scan does,
and only then deletes the fake + lets Sonarr import the verified genuine file. Runs as the same host
cron user beside fake_remux_scan.py, reading/writing a ledger (dict[episodeId -> record]) that
survives across ticks so a crash mid-flight just resumes on the next run.

All decisions (which candidate to grab, when a probe proves a file genuine, what state an episode
moves to) live in the pure fake_remux_replace_logic.py core (see test_fake_remux_replace_logic.py).
This file only talks to Sonarr/ffprobe/Discord and feeds their results in. `FAKE_REMUX_REPLACE_MODE`
gates blast radius: `off` skips entirely, `shadow` previews searches/grabs into outcomes.jsonl with
zero Sonarr mutations, `live` executes grabs/deletes/imports/blocklists.

Runs via `uv run --no-project --python <pin>` (host_python_version in
estate/vars.yml). Config comes from /etc/autofix-fake-remux/config.env — the
same file the detector reads (0600, SONARR_API_KEY + Discord webhook) — plus a FAKE_REMUX_POLICY JSON the pure core
reads (release-group allow/deny, size band, attempt caps — see fake_remux_replace_logic.py).

Usage: fake_remux.py replace   (takes no arguments; -h/--help prints its help)

Run by the fake-remux-reconcile cron (every 20 minutes, under fake_remux_lock). Reads the
file named by FAKE_REMUX_REPLACE_CONFIG (default: autofix-fake-remux/config.env under /etc)
and the ledger (LEDGER_FILE, default replacements.json under /var/lib/autofix-fake-remux),
and writes the state file (REPLACE_STATE_FILE, default replace_state.json in that same
directory). Always exits 0; the state file carries the verdict.
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, cast

# files/ (the install dir on the host): fake_remux_lib's parent, and where host_lib.py sits.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fake_remux_lib import fake_remux_ledger as frl_ledger
from fake_remux_lib import fake_remux_logic as frl
from fake_remux_lib import fake_remux_replace_logic as frl_replace
from fake_remux_lib import fake_remux_scan as scan
from fake_remux_lib.fake_remux_ledger import IN_FLIGHT, Ledger, State
from host_lib import atomic_write, discord_post, log

CONFIG_PATH = os.environ.get(
    "FAKE_REMUX_REPLACE_CONFIG", "/etc/autofix-fake-remux/config.env"
)


class Sonarr(scan.Sonarr):
    """Extends the scan shell's Sonarr client with the endpoints the reconciler needs.

    `_request` and `delete_episodefile` are inherited unchanged from scan.Sonarr. `search_timeout`
    is used only for the interactive /release search, which fans out to every indexer and routinely
    takes 1-3 min — far longer than the 15s HTTP_TIMEOUT that fits the fast queue/grab/delete calls.
    """

    search_timeout = 180

    def release_search(self, episode_id: int) -> list[dict[str, Any]]:
        return cast(
            "list[dict[str, Any]]",
            self._request(
                "/api/v3/release?episodeId=%s" % episode_id, timeout=self.search_timeout
            )
            or [],
        )

    def grab(self, guid: str, indexer_id: int) -> object:
        return self._request(
            "/api/v3/release",
            method="POST",
            data={"guid": guid, "indexerId": indexer_id},
        )

    def queue(self) -> list[dict[str, Any]]:
        page = cast(
            "dict[str, Any]",
            self._request("/api/v3/queue?pageSize=200&includeEpisode=true") or {},
        )
        return page.get("records", [])

    def episodefile_by_episode(self, series_id: int) -> Mapping[str, int | None]:
        eps = cast(
            "list[dict[str, Any]]",
            self._request("/api/v3/episode?seriesId=%s" % series_id) or [],
        )
        return {str(e["id"]): (e.get("episodeFileId") or None) for e in eps}

    def process_downloads(self) -> None:
        self._request(
            "/api/v3/command", method="POST", data={"name": "ProcessMonitoredDownloads"}
        )

    def blocklist_queue_item(self, queue_id: int) -> None:
        self._request(
            "/api/v3/queue/%s?removeFromClient=true&blocklist=true" % queue_id,
            method="DELETE",
        )


def _make_sonarr(cfg: Mapping[str, str]) -> Sonarr:
    timeout = int(cfg.get("HTTP_TIMEOUT", "15"))
    s = Sonarr(cfg["SONARR_URL"], cfg.get("SONARR_API_KEY", ""), timeout)
    s.search_timeout = int(cfg.get("SEARCH_TIMEOUT_S", "180"))
    return s


def _load_policy(cfg: Mapping[str, str]) -> dict[str, Any]:
    path = cfg.get("FAKE_REMUX_POLICY", "/etc/autofix-fake-remux/policy.json")
    if not path or not os.path.exists(path):
        return {}
    with open(path) as fh:
        return json.load(fh)


def _load_json(path: str, default: dict[str, Any]) -> dict[str, Any]:
    if not path or not os.path.exists(path):
        return default
    with open(path) as fh:
        return json.load(fh)


def _save_json(path: str, obj: object) -> None:
    atomic_write(path, json.dumps(obj))


def _queue_by_episode(
    records: Iterable[dict[str, Any]] | None,
) -> dict[str, dict[str, Any]]:
    """episodeId (str) -> queue record, first wins.

    A season-pack item lists several episodes under `episodes`, so it gets mapped under each of
    their ids as well as its own `episodeId`.
    """
    by_ep = {}
    for rec in records or []:
        eids = set()
        if rec.get("episodeId") is not None:
            eids.add(rec["episodeId"])
        for ep in rec.get("episodes") or []:
            if ep.get("id") is not None:
                eids.add(ep["id"])
        for eid in eids:
            by_ep.setdefault(str(eid), rec)
    return by_ep


def _mirrors(
    cands: Iterable[dict[str, Any]] | None, chosen: dict[str, Any]
) -> list[dict[str, Any]]:
    """Return `chosen` first, then any other candidate offering the identical release.

    A mirror upload on a second indexer — so a rejected/dead mirror doesn't waste the tick when
    another copy is grabbable.
    """
    others = [
        c
        for c in (cands or [])
        if c is not chosen and c.get("title") == chosen.get("title")
    ]
    return [chosen] + others


def _try_grab(sonarr: Sonarr, cand: Mapping[str, Any]) -> object:
    """POST the grab; None on a 4xx (e.g.

    "Getting release from indexer failed" — dead mirror, try the next one), re-raise anything else
    so a real outage surfaces as this run's failure.
    """
    try:
        return sonarr.grab(cand["guid"], cand["indexerId"])
    except urllib.error.HTTPError as e:
        if 400 <= e.code < 500:
            log("grab failed for %s: %s" % (cand.get("title"), e))
            return None
        raise


def _host_ffprobe(
    ffprobe_bin: str, path: str, args: Sequence[str], timeout: int
) -> str:
    """Run ffprobe directly on the host.

    Returns stdout, or "" on any failure (a probe glitch / missing file /
    missing binary must SKIP the file, never wrongly flag it).
    """
    try:
        out = subprocess.run(
            [ffprobe_bin, "-v", "error", *args, path],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (
        Exception
    ) as e:  # OSError (no binary/file) / TimeoutExpired — single except, no tuple form
        log("host ffprobe failed for %s: %s" % (path, e))
        return ""
    if out.returncode != 0:
        log("host ffprobe error for %s: %s" % (path, out.stderr.strip()[:200]))
        return ""
    return out.stdout


_VIDEO_EXTS = (".mkv", ".mp4", ".m4v", ".avi", ".ts")


def _resolve_video(host_path: str) -> str | None:
    """The video file to ffprobe.

    A single-file download's outputPath IS the file; a multi-file (folder) download's outputPath is
    the directory — return the largest video inside it. None if the path is missing or has no video
    (the probe then skips and the entry holds — fail-safe).
    """
    if os.path.isfile(host_path):
        return host_path
    if os.path.isdir(host_path):
        best = None
        for root, _dirs, files in os.walk(host_path):
            for name in files:
                if name.lower().endswith(_VIDEO_EXTS):
                    candidate = os.path.join(root, name)
                    try:
                        size = os.path.getsize(candidate)
                    except OSError:
                        continue
                    if best is None or size > best[0]:
                        best = (size, candidate)
        if best is not None:
            return best[1]
    return None


def _probe_completed(
    cfg: Mapping[str, str],
    ledger: Ledger,
    q_by_episode: Mapping[str, Mapping[str, Any]],
    policy: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """ffprobe every fully-downloaded queue item belonging to a grabbed/verifying ledger entry.

    Returns {episodeId: probe} for `advance()`; an entry with no probe stays in verifying and is
    re-checked next tick (download_stall_hours eventually holds it).
    """
    ffprobe_bin = cfg.get("HOST_FFPROBE_BIN", "ffprobe")
    host_data_root = cfg.get("HOST_DATA_ROOT", "")
    window_s = int(cfg.get("PROBE_WINDOW_S", "40"))
    timeout = int(cfg.get("PROBE_TIMEOUT_S", "60"))
    probes = {}
    for rec in ledger.values():
        if rec["state"] not in (State.GRABBED, State.VERIFYING):
            continue
        epk = str(rec["episodeId"])
        chosen = rec.get("chosen") or {}
        item = q_by_episode.get(epk)
        if item is None or item.get("sizeleft", 1) != 0:
            continue
        path = item.get("outputPath")
        if not path:
            # No outputPath on the queue record yet — skip; the entry holds after the stall timeout.
            continue
        host = frl.host_path(path, host_data_root)
        host = _resolve_video(
            host
        )  # a folder download -> the largest video inside; a file -> itself
        if not host:
            # folder with no video, or the path is gone — skip; the entry holds (fail-safe).
            continue
        stream_json = _host_ffprobe(
            ffprobe_bin,
            host,
            [
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream_tags=ENCODER",
                "-of",
                "json",
            ],
            timeout,
        )
        if not stream_json:
            continue  # probe glitch / missing file — skip this tick, don't flag
        keyframe_csv = _host_ffprobe(
            ffprobe_bin,
            host,
            [
                "-select_streams",
                "v:0",
                "-read_intervals",
                "%%+%d" % window_s,
                "-show_entries",
                "frame=key_frame,pts_time",
                "-of",
                "csv=p=0",
            ],
            timeout,
        )
        probes[epk] = {
            "quality": chosen.get("quality"),
            "encoder": frl.parse_encoder_tag(stream_json),
            "keyframes": frl.parse_keyframe_csv(keyframe_csv),
            "window_s": window_s,
            "gop_max_s": policy.get("gop_max_s", 5),
        }
    return probes


def _files_for_ledger(sonarr: Sonarr, ledger: Ledger) -> dict[str, int | None]:
    """Current episodeId -> fileId for every series with a grabbed/verifying/importing ledger entry.

    advance() consults files_by_ep in BOTH the importing branch (has the fake's fileId been replaced
    by Sonarr's import yet) AND the grabbed branch (a grab Sonarr auto-imported left the queue but
    the episode has a NEW file → 'replaced', not a lost grab). Scoping this to 'importing' only left
    that grabbed-branch success path dead in production unless a sibling episode happened to be
    importing at the same tick.
    """
    series_ids = {
        rec["seriesId"] for rec in ledger.values() if rec["state"] in IN_FLIGHT
    }
    files = {}
    for series_id in series_ids:
        files.update(sonarr.episodefile_by_episode(series_id))
    return files


def _execute(
    sonarr: Sonarr,
    actions: Iterable[Mapping[str, Any]],
    cfg: Mapping[str, str],
    ledger: Ledger,
) -> None:
    for act in actions:
        rec = ledger.get(str(act["episodeId"])) or {}
        if act["type"] == "delete_file":
            sonarr.delete_episodefile(
                act["fileId"]
            )  # delete first, like fake_remux_scan.py
            _outcome(cfg, "delete-fake", rec, "fileId=%s" % act["fileId"])
        elif act["type"] == "import":
            sonarr.process_downloads()
            _outcome(cfg, "import", rec, "ProcessMonitoredDownloads")
        elif act["type"] == "blocklist":
            queue_id = act.get("queueId")
            if queue_id is not None:
                sonarr.blocklist_queue_item(queue_id)
            _outcome(cfg, "blocklist", rec, "queueId=%s" % queue_id)


def _outcomes_path(cfg: Mapping[str, str]) -> str:
    base_dir = os.path.dirname(cfg.get("LEDGER_FILE", "")) or "."
    return cfg.get("OUTCOMES_FILE") or os.path.join(base_dir, "outcomes.jsonl")


_OUTCOMES_MAX_BYTES = 1_000_000
_OUTCOMES_KEEP_LINES = 2000


def _trim_outcomes(path: str) -> None:
    """Bound the append-only outcomes log.

    prune_history bounds the ledger, but nothing bounded this. A full rewrite past the cap is
    fine: only real actions get logged, so it grows slowly and trims rarely. Written atomically
    since monitor-bridge doesn't read it, but the ledger writer might.
    """
    try:
        if os.path.getsize(path) <= _OUTCOMES_MAX_BYTES:
            return
        with open(path) as fh:
            lines = fh.readlines()
    except OSError:
        return
    if len(lines) > _OUTCOMES_KEEP_LINES:
        atomic_write(path, "".join(lines[-_OUTCOMES_KEEP_LINES:]))


def _outcome(
    cfg: Mapping[str, str], kind: str, rec: Mapping[str, Any], detail: object
) -> None:
    detail = frl.sanitize(detail)
    log(
        "%s %s %s — %s"
        % (kind, rec.get("series", "?"), rec.get("epLabel", "?"), detail)
    )
    entry = {
        "ts": int(time.time()),
        "kind": kind,
        "episodeId": rec.get("episodeId"),
        "series": rec.get("series"),
        "epLabel": rec.get("epLabel"),
        "detail": detail,
    }
    path = _outcomes_path(cfg)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a") as fh:
        fh.write(json.dumps(entry) + "\n")
    _trim_outcomes(path)


def _alert_transitions(
    cfg: Mapping[str, str], before_states: Mapping[str, State], ledger: Ledger
) -> None:
    """advance() deliberately emits no 'alert' action (it's pure, Discord isn't).

    Alerting instead diffs ledger state: any episode that newly entered held or replaced this tick
    gets one line.
    """
    webhook = cfg.get("ARR_DISCORD_WEBHOOK_URL", "")
    for ep, rec in ledger.items():
        state = rec["state"]
        if state not in (State.HELD, State.REPLACED):
            continue
        if before_states.get(ep) == state:
            continue  # already alerted on a prior tick
        line = "%s [Sonarr] %s %s -> %s (%s)" % (
            "HELD" if state == State.HELD else "Replaced",
            frl.sanitize(rec.get("series")),
            frl.sanitize(rec.get("epLabel")),
            state,
            frl.sanitize(rec.get("reason") or ""),
        )
        log(line)
        discord_post(
            webhook,
            line,
            scan.USER_AGENT,
            log=log,
            marker=scan.DISCORD_MARKER,
            spool_dir=scan.DISCORD_SPOOL_DIR,
        )


def _summarize(ledger: Ledger) -> tuple[bool, str]:
    replaced = sum(1 for r in ledger.values() if r["state"] == State.REPLACED)
    held = sum(1 for r in ledger.values() if r["state"] == State.HELD)
    in_flight = len(ledger) - replaced - held
    msg = "%d replaced / %d in-flight / %d held" % (replaced, in_flight, held)
    return held == 0, msg


def reconcile_once(
    cfg: Mapping[str, str], sonarr: Sonarr | None = None
) -> tuple[bool, str]:
    """One full tick.

    Returns (ok, summary) for the state file. Raises only on a failure that prevents the tick
    running at all (main() records that as ok=false). `sonarr` is an injection seam for tests;
    production leaves it unset and gets the real client.
    """
    mode = cfg.get("FAKE_REMUX_REPLACE_MODE", "shadow").strip().lower()
    if mode == "off":
        return True, "replacer off"
    if sonarr is None and not cfg.get("SONARR_URL"):
        return True, "disabled (no SONARR_URL)"

    policy = _load_policy(cfg)
    ledger = frl_ledger.parse(_load_json(cfg["LEDGER_FILE"], default={}))
    before_states = {ep: rec["state"] for ep, rec in ledger.items()}
    sonarr = sonarr or _make_sonarr(cfg)

    # Adopt a 'detected' entry already downloading in Sonarr, so a lost ledger write never re-grabs.
    if mode == "live":
        pre_queue = _queue_by_episode(sonarr.queue())
        ledger, adopted = frl_replace.adopt_in_flight(
            ledger, pre_queue, int(time.time())
        )
        if adopted:
            _save_json(cfg["LEDGER_FILE"], ledger)

    # 1) search + grab detected entries (respect per-tick cap + spacing)
    for act in frl_replace.plan_searches(ledger, policy):
        cands = sonarr.release_search(act["episodeId"])
        rel, reason = frl_replace.select_replacement(cands, policy)
        rec = ledger[str(act["episodeId"])]
        time.sleep(int(policy.get("search_spacing_s", 20)))
        if rel is None:
            ledger = frl_ledger.move(
                ledger, act["episodeId"], State.HELD, reason=reason
            )
            _outcome(cfg, "no-candidate", rec, reason)
            _save_json(
                cfg["LEDGER_FILE"], ledger
            )  # persist before the next (slow) search
            continue
        _outcome(cfg, "would-grab" if mode != "live" else "grab", rec, rel.get("title"))
        if mode == "live":
            for cand in _mirrors(cands, rel):  # retry the same release across indexers
                resp = _try_grab(sonarr, cand)
                if resp is not None:
                    ledger = frl_ledger.move(
                        ledger,
                        act["episodeId"],
                        State.GRABBED,
                        chosen={
                            "guid": cand["guid"],
                            "indexerId": cand["indexerId"],
                            "title": cand["title"],
                            "quality": frl.Quality.of(cand).name,
                        },
                        lastAction=int(time.time()),
                    )
                    # Persist the grab now: if a later search in this tick raises, the next tick
                    # must not re-grab.
                    _save_json(cfg["LEDGER_FILE"], ledger)
                    break

    # 2) advance grabbed/verifying/importing (live only — the mutating half)
    if mode == "live":
        q = sonarr.queue()
        qbe = _queue_by_episode(q)
        probes = _probe_completed(cfg, ledger, qbe, policy)
        files = _files_for_ledger(sonarr, ledger)
        ledger, actions = frl_replace.advance(
            ledger, qbe, files, probes, policy, int(time.time())
        )
        _execute(sonarr, actions, cfg, ledger)
        _save_json(
            cfg["LEDGER_FILE"], ledger
        )  # persist executed deletes/imports before alerting

    _alert_transitions(cfg, before_states, ledger)
    ledger = frl_replace.prune_history(
        ledger, int(policy.get("history_retention_days", 14)), int(time.time())
    )
    _save_json(cfg["LEDGER_FILE"], ledger)
    return _summarize(ledger)


def main() -> int:
    """Run one reconcile tick end to end and write the state file.

    Loads config, defaults LEDGER_FILE/REPLACE_STATE_FILE, and calls reconcile_once(). A tick
    that raises is caught and recorded as a failed run via scan.write_state rather than
    propagated, so a bad tick pages through the state file instead of crashing the cron. Always
    returns 0 — the exit code carries no information, the state file does.
    """
    cfg = scan.load_config(CONFIG_PATH)
    state_file = cfg.get(
        "REPLACE_STATE_FILE", "/var/lib/autofix-fake-remux/replace_state.json"
    )
    cfg.setdefault("LEDGER_FILE", "/var/lib/autofix-fake-remux/replacements.json")
    log(
        "fake-remux reconcile starting (mode=%s)"
        % cfg.get("FAKE_REMUX_REPLACE_MODE", "shadow")
    )
    try:
        ok, msg = reconcile_once(cfg)
    except (
        Exception
    ) as e:  # a tick that can't run at all is this check's own failure -> page
        ok, msg = False, "fake-remux reconcile error: %s" % e
    log(f"{'OK  ' if ok else 'DOWN'} {msg}")
    scan.write_state(state_file, ok, msg)
    scan.flush_queued_posts(cfg)
    return 0
