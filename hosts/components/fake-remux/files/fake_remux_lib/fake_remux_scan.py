"""fake-remux host scan — the ffprobe-backed twin of autofix.py's queue remediation.

The autofix-bridge sidecar is deliberately zero-privilege (stdlib only, cap_drop ALL, no docker), so
it can't run ffprobe. This host-plane script — a daily cron beside the disk-autoprune one, running as
the sys_user — does the part the sidecar can't: it reads Sonarr's library, runs the host's
ffprobe against each REMUX-quality file, and flags any that are actually re-encodes (long
GOP or a consumer re-encoder ENCODER tag — see fake_remux_logic.py for the signal). Each newly found
fake is enriched with its episodeId and seeded into a persistent ledger (LEDGER_FILE, keyed by
episodeId) that fake_remux_replace.py — the reconciler — reads to search for, grab, verify, and swap
in a genuine replacement; this script itself never deletes a file or re-searches a series. It reports
health the same way the other host crons do: a {ts,ok,msg} state file that fake-remux-health.sh
turns into the fake-remux-scan textfile verdict, plus a per-fake Discord line.

Runs via `uv run --no-project --python <pin>` (host_python_version in
estate/vars.yml). Config comes from /etc/autofix-fake-remux/config.env
(0600, embeds SONARR_API_KEY + the Discord webhook). Sonarr reports its own `/data` view, which
HOST_DATA_ROOT maps to the host path ffprobe opens. An empty SONARR_API_KEY or SONARR_URL disables
the scan, and the state file names which one.

Usage: fake_remux.py scan   (takes no arguments; -h/--help prints its help)

Run by the fake-remux-scan cron (daily, under fake_remux_lock). Reads the file named by
FAKE_REMUX_CONFIG (default: autofix-fake-remux/config.env under /etc), writes the ledger
(LEDGER_FILE) and the state file (STATE_FILE, default state.json under
/var/lib/autofix-fake-remux). Always exits 0; the state file carries the verdict.
"""

import json
import os
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

# files/ (the install dir on the host): fake_remux_lib's parent, and where host_lib.py sits.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fake_remux_lib import fake_remux_logic as frl

from host_lib import (
    atomic_write,
    discord_post,
    flush_discord_spool,
    log,
    parse_env_file,
)

CONFIG_PATH = os.environ.get("FAKE_REMUX_CONFIG", "/etc/autofix-fake-remux/config.env")
USER_AGENT = "autofix-fake-remux"
# They hold fake_remux_lock, so they never flush the spool at the same time.
DISCORD_SPOOL_DIR = "/var/lib/autofix-fake-remux/discord-spool"
DISCORD_MARKER = (
    "📼 fake-remux:"  # self-identifying prefix on posts (the UA is header-only)
)


def flush_queued_posts(cfg: dict) -> None:
    """Post what an outage queued in DISCORD_SPOOL_DIR, whether or not this run had news.

    Each cron posts only when it acts, so without this a queued post waited for the next
    replacement or repair, which can be weeks away.
    """
    flush_discord_spool(
        DISCORD_SPOOL_DIR, cfg.get("ARR_DISCORD_WEBHOOK_URL", ""), USER_AGENT, log=log
    )


def load_config(path: str = CONFIG_PATH) -> dict:
    """Return os.environ overlaid with the env file at `path`, when it exists.

    The sibling scripts import this copy. The reconciler passes its own path, because it reads
    FAKE_REMUX_REPLACE_CONFIG rather than FAKE_REMUX_CONFIG.
    """
    cfg = dict(os.environ)
    if os.path.exists(path):
        cfg.update(parse_env_file(path))
    return cfg


class Sonarr:
    """Thin client for the parts of Sonarr's v3 API the fake-remux scan needs.

    Attributes:
        base: Sonarr's base URL, trailing slash stripped.
        api_key: the Sonarr API key, sent as the X-Api-Key header.
        timeout: default per-request timeout in seconds; overridable per call.
    """

    def __init__(self, base: str, api_key: str, timeout: int) -> None:
        self.base = base.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _request(
        self,
        path: str,
        method: str = "GET",
        data: Mapping[str, object] | None = None,
        timeout: int | None = None,
    ) -> object:
        url = self.base + path
        body = json.dumps(data).encode() if data is not None else None
        headers = {"X-Api-Key": self.api_key, "User-Agent": USER_AGENT}
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, headers=headers, data=body, method=method)
        eff_timeout = self.timeout if timeout is None else timeout
        with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None

    def series(self) -> list[dict[str, Any]]:
        return cast("list[dict[str, Any]]", self._request("/api/v3/series") or [])

    def episodefiles(self, series_id: int | None) -> list[dict[str, Any]]:
        return cast(
            "list[dict[str, Any]]",
            self._request("/api/v3/episodefile?seriesId=%s" % series_id) or [],
        )

    def episodes(self, series_id: int | None) -> list[dict[str, Any]]:
        return cast(
            "list[dict[str, Any]]",
            self._request("/api/v3/episode?seriesId=%s" % series_id) or [],
        )

    def delete_episodefile(self, file_id: int) -> None:
        self._request("/api/v3/episodefile/%s" % file_id, method="DELETE")


def ffprobe(ffprobe_bin: str, path: str, args: Sequence[str], timeout: int) -> str:
    """Probe a library file with the host's ffprobe.

    `path` is a host path: the caller has already mapped Sonarr's `/data` view through
    `frl.host_path`.

    Returns stdout, or "" on any failure — a probe glitch, a missing binary, or a wrong path SKIPS
    the file, never flags it. That asymmetry is the whole safety property: this scan seeds a ledger
    the LIVE reconciler acts on, so a false negative costs one missed fake and a false positive
    costs a real file.
    """
    argv = [ffprobe_bin, "-v", "error", *args, path]
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        log("ffprobe failed for %s: %s" % (path, e))
        return ""
    if out.returncode != 0:
        log("ffprobe error for %s: %s" % (path, out.stderr.strip()[:200]))
        return ""
    return out.stdout


def probe_candidate(
    cand: Mapping[str, Any],
    ffprobe_bin: str,
    window_s: int,
    timeout: int,
    host_data_root: str = "",
) -> dict[str, Any] | None:
    """Enrich one remux candidate with its ENCODER tag + keyframe times.

    Returns None when the file couldn't be probed (skipped, not flagged).

    `cand["path"]` is Sonarr's own `/data/...` view; host_data_root maps it to the host path (an
    empty value leaves it alone, so the probe simply finds nothing and the file is skipped).
    """
    probe_path = frl.host_path(cand["path"], host_data_root)
    stream_json = ffprobe(
        ffprobe_bin,
        probe_path,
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
        return None
    encoder = frl.parse_encoder_tag(stream_json)
    keyframes = []
    # Encoder tag alone is decisive; only pay for the keyframe read when the tag didn't already flag it.
    if not frl.encoder_is_reencoder(encoder, frl.DEFAULT_RE_ENCODER_MARKERS):
        kf_csv = ffprobe(
            ffprobe_bin,
            probe_path,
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
        keyframes = frl.parse_keyframe_csv(kf_csv)
    probed = dict(cand)
    probed["encoder"] = encoder
    probed["keyframes"] = keyframes
    return probed


def held_set_changed(path: str, fakes: list) -> bool:
    """Record the held episode ids at `path` and say whether they differ from the last scan.

    An empty `fakes` removes the record, so a hold that ends and returns posts again.
    """
    ids = sorted(str(f["episodeId"]) for f in fakes)
    previous = None
    if os.path.exists(path):
        with open(path) as fh:
            previous = json.load(fh)
    if not ids:
        if previous is not None:
            os.remove(path)
        return False
    if previous == ids:
        return False
    atomic_write(path, json.dumps(ids))
    return True


def hold_notice(fakes: list, max_per_scan: int, named: int = 3) -> str:
    """Name the first few held episodes in the Discord post for a held scan."""
    shown = ", ".join(
        frl.sanitize(f.get("relativePath"), 80)
        for f in sorted(fakes, key=lambda f: str(f["episodeId"]))[:named]
    )
    more = len(fakes) - named
    if more > 0:
        shown += " and %d more" % more
    return "%d fakes — holding (max %d), investigate: %s" % (
        len(fakes),
        max_per_scan,
        shown,
    )


def write_state(state_file: str, ok: bool, msg: str) -> None:
    atomic_write(
        state_file, json.dumps({"ts": int(time.time()), "ok": bool(ok), "msg": msg})
    )


def scan(
    cfg: Mapping[str, str],
    sonarr_cls: type[Sonarr] = Sonarr,
    post: Callable[..., object] = discord_post,
) -> tuple[bool, str]:
    """One full scan.

    `sonarr_cls` and `post` are the seams a test replaces; the cron passes neither.

    Returns (ok, summary) for the state file. Raises only on a Sonarr failure that prevents the scan
    running at all (main() records that as ok=false).
    """
    api_key = cfg.get("SONARR_API_KEY", "")
    if not api_key:
        return True, "disabled (no Sonarr API key)"
    base = cfg.get("SONARR_URL", "")
    if not base:
        return True, "disabled (no SONARR_URL)"

    gop_max_s = float(cfg.get("GOP_MAX_S", "5"))
    window_s = int(cfg.get("PROBE_WINDOW_S", "40"))
    max_per_scan = int(cfg.get("MAX_PER_SCAN", "5"))
    timeout = int(cfg.get("PROBE_TIMEOUT_S", "60"))
    ffprobe_bin = cfg.get("FFPROBE_BIN", "ffprobe")
    host_data_root = cfg.get("HOST_DATA_ROOT", "")
    webhook = cfg.get("ARR_DISCORD_WEBHOOK_URL", "")
    ledger_file = cfg.get(
        "LEDGER_FILE", "/var/lib/autofix-fake-remux/replacements.json"
    )

    sonarr = sonarr_cls(base, api_key, int(cfg.get("HTTP_TIMEOUT", "15")))

    candidates = []
    file_to_episode = {}
    for s in sonarr.series():
        sid = s.get("id")
        candidates.extend(
            frl.remux_candidates(sonarr.episodefiles(sid), s.get("title") or "?")
        )
        file_to_episode.update(frl.episode_file_map(sonarr.episodes(sid)))

    probed, skipped = [], 0
    for cand in candidates:
        p = probe_candidate(cand, ffprobe_bin, window_s, timeout, host_data_root)
        if p is None:
            skipped += 1
        else:
            probed.append(p)

    fakes = frl.select_fakes(
        probed, window_s, gop_max_s, frl.DEFAULT_RE_ENCODER_MARKERS
    )
    # Drop a fake with no monitored episode: the reconciler correlates everything by episodeId.
    fakes = [
        {**f, "episodeId": file_to_episode[f["fileId"]]}
        for f in fakes
        if f["fileId"] in file_to_episode
    ]

    ledger = {}
    if os.path.exists(ledger_file):
        with open(ledger_file) as fh:
            ledger = json.load(fh)

    new_fakes = [f for f in fakes if str(f["episodeId"]) not in ledger]
    ledger, held = frl.seed_ledger(ledger, fakes, max_per_scan, int(time.time()))
    atomic_write(ledger_file, json.dumps(ledger))

    held_file = ledger_file + ".held"
    if held:
        ok = False
        summary = hold_notice(new_fakes, max_per_scan)
        if held_set_changed(held_file, new_fakes):
            post(
                webhook,
                summary,
                USER_AGENT,
                log=log,
                marker=DISCORD_MARKER,
                spool_dir=DISCORD_SPOOL_DIR,
            )
    else:
        held_set_changed(held_file, [])
        for f in new_fakes:
            line = frl.format_fake_line("Seeded for replacement", f)
            log(line)
            post(
                webhook,
                line,
                USER_AGENT,
                log=log,
                marker=DISCORD_MARKER,
                spool_dir=DISCORD_SPOOL_DIR,
            )
        ok = True
        summary = (
            "seeded %d fake(s) for replacement" % len(new_fakes)
            if fakes
            else "library clean"
        )

    if skipped:
        summary += " (%d candidate(s) unprobed — jellyfin unavailable?)" % skipped
    return ok, summary


def main(
    cfg: dict | None = None,
    run: Callable[[dict], tuple[bool, str]] = scan,
) -> int:
    """Run one scan end to end and write the state file.

    A scan that raises is caught and recorded as a failed run via write_state rather than
    propagated, so a bad scan pages through the state file instead of crashing the cron. Always
    returns 0 — the exit code carries no information, the state file does. `cfg` and `run` are
    the seams a test replaces; the cron passes neither.
    """
    cfg = load_config() if cfg is None else cfg
    state_file = cfg.get("STATE_FILE", "/var/lib/autofix-fake-remux/state.json")
    log("fake-remux scan starting")
    try:
        ok, msg = run(cfg)
    except (
        Exception
    ) as e:  # a scan that can't run at all is this check's own failure -> page
        ok, msg = False, "fake-remux scan error: %s" % e
    log(f"{'OK  ' if ok else 'DOWN'} {msg}")
    write_state(state_file, ok, msg)
    flush_queued_posts(cfg)
    return 0
