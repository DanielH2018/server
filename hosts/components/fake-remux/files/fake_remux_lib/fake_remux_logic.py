"""Pure decision core for the fake-remux host scan (fake_remux_scan.py).

Split from the I/O shell so it stays stdlib-only (runs via `uv run --no-project --python <pin>`,
host_python_version in estate/vars.yml) and fully
unit-testable without HTTP or ffprobe. The shell reads Sonarr's library, runs the host's ffprobe,
and hands the results here to decide which "remux"-quality files are actually re-encodes.

The signal (definitive, codec/resolution/size-independent): a genuine Blu-ray remux preserves
the source video stream, so its
per-stream ENCODER tag is never a consumer re-encoder and its GOP stays short (~1-2 s). A file that
CLAIMS a remux quality but whose video stream was re-encoded gives itself away two ways —
  - the ENCODER tag names a re-encoder (x264/x265/*_qsv/*_nvenc/Lavc/handbrake …), the cheap
    metadata-only tell; or
  - the keyframe interval (GOP) exceeds a threshold real remuxes never reach.
The NTRX "BD Remux 1080p AVC" that shipped a 10.4 s-GOP hevc_qsv re-encode trips both.
"""

from collections.abc import Iterable, Mapping
from itertools import pairwise
from typing import Any, NamedTuple

from fake_remux_lib.fake_remux_ledger import Ledger, State


# Encoder-tag markers of consumer re-encodes; a remux keeps the disc's tag, never one of these.
DEFAULT_RE_ENCODER_MARKERS = (
    "x264",
    "x265",
    "libx264",
    "libx265",
    "hevc_qsv",
    "h264_qsv",
    "hevc_nvenc",
    "h264_nvenc",
    "hevc_amf",
    "h264_amf",
    "hevc_vaapi",
    "h264_vaapi",
    "lavc",
    "handbrake",
)


def sanitize(s: object, maxlen: int = 160) -> str:
    """Neutralize adversary-controlled text before it enters a Discord-bound string.

    Collapses whitespace, defuses @mentions/backticks, and caps length. Used on release paths
    and encoder tags.
    """
    s = "?" if s is None else str(s)
    s = " ".join(s.split())
    s = s.replace("@", "(at)").replace("`", "'")
    if len(s) > maxlen:
        s = s[: maxlen - 3] + "..."
    return s


class Quality(NamedTuple):
    """The quality Sonarr attaches to an episode file, a release or a queue item.

    Attributes:
      id: Sonarr's quality id, or None when the response omits it.
      name: the quality's display name, such as "Bluray-1080p Remux", or None when omitted.
    """

    id: int | None
    name: str | None

    @classmethod
    def of(cls, obj: Mapping[str, Any]) -> Quality:
        """The quality nested at `obj["quality"]["quality"]`; a missing level reads as unknown."""
        q = (obj.get("quality") or {}).get("quality") or {}
        return cls(q.get("id"), q.get("name"))


def is_remux_quality(quality_name: str | None) -> bool:
    return "remux" in (quality_name or "").lower()


def remux_candidates(
    episodefiles: Iterable[Mapping[str, Any]], series_title: str
) -> list[dict[str, Any]]:
    """Return one series' remux-quality files, flattened for the probe/report/delete steps.

    `path` is the ABSOLUTE library path (Sonarr mounts containers/data at /data; jellyfin
    mounts the same tree at /data/media, so this path resolves unchanged inside jellyfin for
    ffprobe). Files with no path are skipped (nothing to probe).
    """
    out = []
    for ef in episodefiles:
        quality = Quality.of(ef).name
        if not is_remux_quality(quality):
            continue
        path = ef.get("path")
        if not path:
            continue
        out.append(
            {
                "fileId": ef.get("id"),
                "seriesId": ef.get("seriesId"),
                "seriesTitle": series_title,
                "path": path,
                "relativePath": ef.get("relativePath") or path,
                "quality": quality,
                "codec": (ef.get("mediaInfo") or {}).get("videoCodec"),
            }
        )
    return out


def parse_encoder_tag(ffprobe_stream_json: str | None) -> str | None:
    """Return the video stream's ENCODER tag from ffprobe stream_tags=ENCODER output, or None.

    Reads `ffprobe -show_entries stream_tags=ENCODER -of json` output. Never raises on
    malformed input (a probe glitch must not flag a file).
    """
    import json

    if not ffprobe_stream_json:
        return None
    # Keep a single-exception `except`: ruff targets 3.14 and rewrites a tuple into PEP 758
    # `except A, B`, which older tooling may not parse.
    try:
        data = json.loads(ffprobe_stream_json)
    except ValueError:
        return None
    streams = data.get("streams") or [] if isinstance(data, dict) else []
    for s in streams:
        enc = (s.get("tags") or {}).get("ENCODER")
        if enc:
            return enc
    return None


def parse_keyframe_csv(text: str | None) -> list[float]:
    """Return keyframe presentation timestamps parsed from ffprobe CSV output.

    Reads `ffprobe -show_entries frame=key_frame,pts_time -of csv=p=0` output (each line
    `<key_frame>,<pts_time>`). Keeps only rows flagged as a keyframe with a numeric time;
    malformed rows are skipped.
    """
    times = []
    for line in (text or "").splitlines():
        parts = line.split(",")
        if len(parts) < 2 or parts[0].strip() != "1":
            continue
        try:
            times.append(float(parts[1]))
        except ValueError:
            continue
    return times


def encoder_is_reencoder(encoder_tag: str | None, markers: Iterable[str]) -> bool:
    """True if a video-stream ENCODER tag names a consumer re-encoder (case-insensitive substring)."""
    tag = (encoder_tag or "").lower()
    if not tag:
        return False
    return any(m.lower() in tag for m in markers)


def max_keyframe_gap(
    keyframe_times: Iterable[float | None] | None, probe_window_s: float
) -> float:
    """Largest gap (seconds) between consecutive keyframes.

    With fewer than two keyframes in the probed window the GOP is at least the window length, so
    return the window itself.
    """
    times = sorted(t for t in (keyframe_times or []) if t is not None)
    if len(times) < 2:
        return float(probe_window_s)
    return max(b - a for a, b in pairwise(times))


def gop_exceeds(
    keyframe_times: Iterable[float | None] | None,
    probe_window_s: float,
    gop_max_s: float,
) -> bool:
    return max_keyframe_gap(keyframe_times, probe_window_s) > gop_max_s


def reencode_evidence(
    quality: str | None,
    encoder: str | None,
    keyframe_times: Iterable[float | None] | None,
    probe_window_s: float,
    gop_max_s: float,
    markers: Iterable[str],
) -> str | None:
    """Why a remux-quality file is really a re-encode, or None if it looks genuine.

    Encoder tag first (metadata-only, cheapest); GOP is the backstop when a re-encode stripped the
    tag.
    """
    if not is_remux_quality(quality):
        return None
    if encoder_is_reencoder(encoder, markers):
        return "encoder=%s" % sanitize(encoder, 60)
    if gop_exceeds(keyframe_times, probe_window_s, gop_max_s):
        return "GOP=%.1fs" % max_keyframe_gap(keyframe_times, probe_window_s)
    return None


def select_fakes(
    probed: Iterable[Mapping[str, Any]],
    probe_window_s: float,
    gop_max_s: float,
    markers: Iterable[str],
) -> list[dict[str, Any]]:
    """Filter probed candidates down to the re-encoded remuxes.

    Each candidate arrives enriched by the shell with `encoder` + `keyframes`. Each fake returned
    is tagged with the `evidence` string for the report.
    """
    out = []
    for p in probed:
        ev = reencode_evidence(
            p.get("quality"),
            p.get("encoder"),
            p.get("keyframes"),
            probe_window_s,
            gop_max_s,
            markers,
        )
        if ev:
            fake = dict(p)
            fake["evidence"] = ev
            out.append(fake)
    return out


def format_fake_line(verb: str, fake: Mapping[str, Any]) -> str:
    return "%s [Sonarr] %s — claims %s but %s" % (
        verb,
        sanitize(fake.get("relativePath")),
        sanitize(fake.get("quality"), 60),
        sanitize(fake.get("evidence"), 80),
    )


def episode_file_map(
    episodes: Iterable[Mapping[str, Any]] | None,
) -> dict[int, int | None]:
    """Map episodeFileId -> episodeId for MONITORED episodes only.

    A fake on an unmonitored episode (e.g. one the operator has already watched and deliberately
    unmonitored) must not be seeded for replacement, so it is excluded here.
    """
    out = {}
    for ep in episodes or []:
        fid = ep.get("episodeFileId")
        if fid and ep.get("monitored"):
            out[fid] = ep.get("id")
    return out


def seed_ledger(
    ledger: Ledger, fakes: Iterable[Mapping[str, Any]], max_concurrent: int, now: float
) -> tuple[Ledger, bool]:
    """Add newly-detected fakes to the reconciler's ledger as 'detected'.

    Each fake carries an `episodeId`; entries are keyed by str(episodeId) to match
    fake_remux_replace_logic.py's correlation. A single pass finding more than max_concurrent NEW
    fakes is a systemic import/rule bug, not N independent bad grabs: seed none and report held so
    the detector pages instead of handing the reconciler a flood of replacements to chase.
    """
    new = [f for f in fakes if str(f["episodeId"]) not in ledger]
    if len(new) > int(max_concurrent):
        return ledger, True
    out = dict(ledger)
    for f in new:
        out[str(f["episodeId"])] = {
            "episodeId": f["episodeId"],
            "seriesId": f["seriesId"],
            "series": f.get("seriesTitle"),
            "epLabel": f.get("relativePath"),
            "fakeFileId": f["fileId"],
            "fakePath": f.get("path"),
            "evidence": f.get("evidence"),
            "state": State.DETECTED,
            "attempts": 0,
            "firstSeen": now,
            "lastAction": now,
            "reason": "",
        }
    return out, False


def host_path(path: str, host_data_root: str) -> str:
    """Map a Sonarr path (its `/data` container view) to the host path an ffprobe can open.

    Lives here rather than in either caller because BOTH host crons need it: the scan probes the
    library under /data/media and the reconciler probes downloads under /data/torrents.

    Only the leading `/data` is rewritten. An empty host_data_root leaves the path unchanged, which
    makes the probe fail safe: it opens nothing, returns "", and the file is SKIPPED rather than
    flagged. That direction matters — a path-mapping mistake must never manufacture a fake.
    """
    if host_data_root and path.startswith("/data/"):
        return host_data_root.rstrip("/") + path[len("/data") :]
    return path
