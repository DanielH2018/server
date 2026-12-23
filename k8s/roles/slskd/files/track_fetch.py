#!/usr/bin/env python3
"""Fetch the missing tracks of a stuck Lidarr album one at a time from Soulseek.

Soularr and Lidarr's own searches look for whole albums. An album that neither finds within
`STUCK_DAYS` of first being seen missing is stuck: often a compilation or a box set, where no
one shares the whole release but many share its songs. Each cycle this sidecar searches slskd
for a few of the stuck albums' missing tracks, one track per search, and downloads a file whose
name carries the track's whole title, version included, and whose length matches the track's
duration. Once the file has
arrived, it imports it onto that one track with Lidarr's `ManualImport`, but only when Lidarr's
own tag match names the same song. The album stays wanted until every track has a file.

Paced for a shared Soulseek account: `SEARCHES_PER_CYCLE` searches every `INTERVAL` seconds,
one track per album per cycle in turn, and a track that finds nothing waits `RETRY_HOURS`,
doubling up to `MAX_RETRY_DAYS`, before it is searched again. A disconnected slskd (HTTP 409)
ends the cycle. The state file on the slskd-config claim keeps each album's first-seen time,
each track's retry schedule and the downloads in flight across restarts.

Each cycle first deletes downloads that no library entry shares once they are `UNLINKED_DAYS`
old (`downloads_dir.sweep`).

`DRY_RUN` (true unless set to 0, false or no) searches and logs each match but downloads,
imports and deletes nothing. The loop never exits: a failed cycle is logged and the next one runs.

Usage:

    python /app/track_fetch.py [--once]

Environment: LIDARR_URL, LIDARR_API_KEY, SLSKD_URL, DOWNLOADS_DIR, STATE_FILE, HEARTBEAT_FILE,
INTERVAL, SEARCHES_PER_CYCLE, STUCK_DAYS, RETRY_HOURS, MAX_RETRY_DAYS, DRY_RUN, UNLINKED_DAYS.

Tests: uv run pytest k8s/roles/slskd/tests/test_track_fetch.py
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from downloads_dir import local_path, sweep
from track_titles import (
    filename_titles,
    is_other_recording_folder,
    normalise,
    title_key,
)


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


LIDARR_URL = _env("LIDARR_URL", "http://lidarr:8686").rstrip("/")
LIDARR_API_KEY = _env("LIDARR_API_KEY", "")
SLSKD_URL = _env("SLSKD_URL", "http://127.0.0.1:5030").rstrip("/")
DOWNLOADS_DIR = Path(_env("DOWNLOADS_DIR", "/data/torrents/slskd"))
STATE_FILE = Path(_env("STATE_FILE", "/state/track-fetch.json"))
HEARTBEAT_FILE = Path(_env("HEARTBEAT_FILE", "/tmp/heartbeat"))
INTERVAL = int(_env("INTERVAL", "600"))
SEARCHES_PER_CYCLE = int(_env("SEARCHES_PER_CYCLE", "12"))
STUCK_DAYS = float(_env("STUCK_DAYS", "7"))
RETRY_HOURS = float(_env("RETRY_HOURS", "24"))
MAX_RETRY_DAYS = float(_env("MAX_RETRY_DAYS", "14"))
DRY_RUN = _env("DRY_RUN", "true").strip().lower() not in ("0", "false", "no")

DAY = 86400
HTTP_TIMEOUT = 30
SEARCH_TIMEOUT_MS = 15000
SEARCH_POLL_S = 5
# A download that has not arrived in this long is dropped and its track retried later.
PENDING_TIMEOUT = 6 * 3600
# A file this many seconds longer or shorter than the track is another recording.
DURATION_TOLERANCE_S = 5
VARIOUS_ARTISTS = "variousartists"
# Lossy first, as Soularr's allowed_filetypes order is.
EXTENSIONS = ("mp3", "flac")
MIN_MP3_BITRATE = 256
PAGE_SIZE = 1000

# The parsed JSON body of one HTTP call, or None; `request` below, or a test's fake.
Request = Callable[..., object]


class Disconnected(Exception):
    """slskd answered 409: it is not connected to the Soulseek server."""


def log(*parts: object) -> None:
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), *parts, flush=True)


def request(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: object = None,
    timeout: float = HTTP_TIMEOUT,
) -> object:
    """One HTTP call to Lidarr or slskd."""
    hdrs = {"User-Agent": "track-fetch", **(headers or {})}
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, headers=hdrs, data=body, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else None


def slskd(
    request_: Request, path: str, method: str = "GET", data: object = None
) -> object:
    """One call to slskd's API.

    Raises:
        Disconnected: slskd answered 409.
    """
    url = "%s/api/v0/%s" % (SLSKD_URL, path)
    try:
        return request_(url, method=method, data=data)
    except urllib.error.HTTPError as e:
        if e.code != 409:
            raise
        e.close()
        raise Disconnected(url) from e


@dataclass(frozen=True)
class Album:
    """One monitored album Lidarr lists as missing.

    Attributes:
        id: Lidarr's album id.
        artist_id: Its artist.
        artist: The artist's name.
        release_id: Its monitored release, or None when it has none.
    """

    id: int
    artist_id: int
    artist: str
    release_id: int | None


@dataclass(frozen=True)
class Track:
    """One track of a stuck album that has no file.

    Attributes:
        id: Lidarr's track id.
        title: The track's title.
        duration_s: Its length in seconds, or None when Lidarr has none.
        album_id: Its album.
        release_id: The album's monitored release, which `id` belongs to.
        artist_id: The album's artist.
        artist: The album artist's name, which a compilation's search leaves out.
        recording_id: Its MusicBrainz recording id, or "" when Lidarr has none. A pending
            record saved before track-fetch read the id loads with "".
    """

    id: int
    title: str
    duration_s: float | None
    album_id: int
    release_id: int
    artist_id: int
    artist: str
    recording_id: str = ""

    def query(self) -> str:
        """The slskd search text: the title, with the artist unless it is a compilation."""
        title = (
            re.sub(r"\s*[(\[（【].*?[)\]）】]", "", self.title).strip() or self.title
        )
        if normalise(self.artist) == VARIOUS_ARTISTS:
            return title
        return "%s %s" % (self.artist, title)


@dataclass(frozen=True)
class Candidate:
    """A file one Soulseek peer offers.

    Attributes:
        username: The peer.
        filename: The file's full remote path.
        size: Its size in bytes.
    """

    username: str
    filename: str
    size: int


@dataclass(frozen=True)
class TagMatch:
    """A track Lidarr's manual-import view matches a downloaded file's tags to.

    Attributes:
        id: Lidarr's track id, of any album.
        title: Its title.
        recording_id: Its MusicBrainz recording id, or "" when Lidarr has none.
    """

    id: int
    title: str
    recording_id: str


@dataclass(frozen=True)
class Pending:
    """A download in flight, and the track it is for.

    Attributes:
        track: The track the file is for.
        path: Where slskd will put the finished file.
        size: Its expected size in bytes.
        enqueued: Epoch seconds the download was asked for.
    """

    track: Track
    path: str
    size: int
    enqueued: float


@dataclass
class State:
    """What the loop keeps on the claim between cycles and restarts.

    Attributes:
        first_seen: album id -> epoch seconds the fetcher first saw it missing.
        tries: track id -> [searches that found nothing, epoch seconds it may search again].
        album_turn: album id -> epoch seconds a track of it was last searched.
        pending: The downloads in flight.
    """

    first_seen: dict[str, float] = field(default_factory=dict)
    tries: dict[str, list[float]] = field(default_factory=dict)
    album_turn: dict[str, float] = field(default_factory=dict)
    pending: list[Pending] = field(default_factory=list)


def load_state(path: Path) -> State | None:
    """The saved state, or None when the fetcher has never run."""
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    return State(
        first_seen=raw.get("first_seen", {}),
        tries=raw.get("tries", {}),
        album_turn=raw.get("album_turn", {}),
        pending=[
            Pending(Track(**p["track"]), p["path"], p["size"], p["enqueued"])
            for p in raw.get("pending", [])
        ],
    )


def save_state(path: Path, state: State) -> None:
    """Writes `state` atomically, so an interrupted write never leaves half a file."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(state)))
    tmp.replace(path)


def monitored_release(album: object) -> int | None:
    """The monitored release of one Lidarr album resource, or None when it has none.

    Raises:
        ValueError: The answer is not an album.
    """
    if not isinstance(album, dict):
        raise ValueError("Lidarr's album answered no object")
    return next(
        (rel["id"] for rel in album.get("releases") or [] if rel.get("monitored")),
        None,
    )


def parse_albums(page: object) -> list[Album]:
    """Albums from one full page of Lidarr's `wanted/missing`.

    Raises:
        ValueError: The answer is not a full page.
    """
    if not isinstance(page, dict) or page["totalRecords"] > len(page["records"]):
        raise ValueError("Lidarr's wanted/missing answered no full page")
    return [
        Album(
            id=r["id"],
            artist_id=r["artistId"],
            artist=r["artist"]["artistName"],
            release_id=monitored_release(r),
        )
        for r in page["records"]
    ]


def stuck_albums(
    albums: list[Album], state: State, now: float, first_run: bool
) -> list[Album]:
    """The missing albums first seen at least `STUCK_DAYS` ago, recording new ones.

    On the first run every album already missing counts as stuck. An album no longer missing
    is forgotten.
    """
    seen_ago = now - STUCK_DAYS * DAY if first_run else now
    ids = {str(a.id) for a in albums}
    state.first_seen = {k: v for k, v in state.first_seen.items() if k in ids}
    for a in albums:
        state.first_seen.setdefault(str(a.id), seen_ago)
    return [a for a in albums if now - state.first_seen[str(a.id)] >= STUCK_DAYS * DAY]


def due(track_id: int, state: State, now: float) -> bool:
    """Whether a track's retry wait has run out."""
    entry = state.tries.get(str(track_id))
    return entry is None or now >= entry[1]


def back_off(track_id: int, state: State, now: float) -> None:
    """Records a search that found nothing, doubling the track's wait up to the cap."""
    count = state.tries.get(str(track_id), [0, 0])[0] + 1
    wait = min(RETRY_HOURS * 3600 * 2 ** (count - 1), MAX_RETRY_DAYS * DAY)
    state.tries[str(track_id)] = [count, now + wait]


def choose_file(track: Track, responses: object) -> Candidate | None:
    """The best file for `track` among slskd's search responses, or None.

    A file qualifies when its extension is in `EXTENSIONS`, an MP3 reaches `MIN_MP3_BITRATE`,
    one of its `filename_titles` is the track's title, it is not from a live or covers album the track
    is not from, and its length is within `DURATION_TOLERANCE_S` of the track's. Among those,
    MP3 beats FLAC, then a free upload slot, then the faster peer.
    """
    if not isinstance(responses, list):
        raise ValueError("slskd's search responses answered no list")
    if track.duration_s is None:
        return None
    title = title_key(track.title)
    best = None
    for response in responses:
        for f in response.get("files") or []:
            ext = (f.get("extension") or f["filename"].rsplit(".", 1)[-1]).lower()
            if ext not in EXTENSIONS:
                continue
            if ext == "mp3" and (f.get("bitRate") or 0) < MIN_MP3_BITRATE:
                continue
            length = f.get("length")
            if length is None or abs(length - track.duration_s) > DURATION_TOLERANCE_S:
                continue
            if not title or title not in filename_titles(f["filename"]):
                continue
            if is_other_recording_folder(f["filename"], track.title):
                continue
            rank = (
                EXTENSIONS.index(ext),
                not response.get("hasFreeUploadSlot"),
                -(response.get("uploadSpeed") or 0),
            )
            if best is None or rank < best[0]:
                best = (rank, Candidate(response["username"], f["filename"], f["size"]))
    return None if best is None else best[1]


@dataclass(frozen=True)
class Env:
    """The boundaries a cycle reaches through; a test passes fakes.

    Attributes:
        request: Makes one HTTP call to Lidarr or slskd.
        downloads_dir: slskd's downloads folder, as this container mounts it.
        dry_run: search and log each match, and download and import nothing.
        sleep: Waits between polls of a running search.
    """

    request: Request = request
    downloads_dir: Path = DOWNLOADS_DIR
    dry_run: bool = DRY_RUN
    sleep: Callable[[float], None] = time.sleep


def missing_tracks(request_: Request, album: Album) -> list[Track]:
    """The file-less tracks of an album's monitored release."""
    if album.release_id is None:
        return []
    rows = request_(
        "%s/api/v1/track?albumReleaseId=%d" % (LIDARR_URL, album.release_id),
        headers={"X-Api-Key": LIDARR_API_KEY},
    )
    if not isinstance(rows, list):
        raise ValueError("Lidarr's track answered no list")
    return [
        Track(
            id=t["id"],
            title=t["title"],
            duration_s=t["duration"] / 1000 if t.get("duration") else None,
            album_id=album.id,
            release_id=album.release_id,
            artist_id=album.artist_id,
            artist=album.artist,
            recording_id=t.get("foreignRecordingId") or "",
        )
        for t in rows
        if not t.get("hasFile")
    ]


def current_track(track: Track, file_less: list[Track]) -> Track | None:
    """The track a download for `track` belongs on now, among `file_less`, or None.

    `file_less` holds the file-less tracks of the album's monitored release as it stands at
    import. While that release is still `track`'s, the answer is `track` itself if it is
    still without a file. Once the album has moved to another release, the answer is that
    release's file-less track of the same title.
    """
    key = title_key(track.title)
    return next(
        (
            t
            for t in file_less
            if (
                t.id == track.id
                if t.release_id == track.release_id
                else title_key(t.title) == key
            )
        ),
        None,
    )


def tags_agree(matched: list[TagMatch], track: Track) -> bool:
    """Whether Lidarr's tag match for a file allows importing it onto `track`.

    It does when the tags match no track at all, or when one matched track is `track`, has
    its title, or is the same MusicBrainz recording. A single's tags often name its original
    album, so a same-titled track of another album is Lidarr agreeing on the song. The
    recording id covers a title Lidarr spells in another script or romanization.
    """
    key = title_key(track.title)
    return not matched or any(
        t.id == track.id
        or title_key(t.title) == key
        or (track.recording_id != "" and t.recording_id == track.recording_id)
        for t in matched
    )


def search(env: Env, track: Track) -> object:
    """Runs one slskd search for `track` and returns its responses."""
    request_ = env.request
    created = slskd(
        request_,
        "searches",
        method="POST",
        data={
            "searchText": track.query(),
            "searchTimeout": SEARCH_TIMEOUT_MS,
            "filterResponses": True,
            "minimumResponseFileCount": 1,
            "responseLimit": 100,
        },
    )
    if not isinstance(created, dict):
        raise ValueError("slskd's searches answered no object")
    deadline = time.time() + SEARCH_TIMEOUT_MS / 1000 + 60
    while time.time() < deadline:
        env.sleep(SEARCH_POLL_S)
        status = slskd(request_, "searches/%s" % created["id"])
        if isinstance(status, dict) and status.get("isComplete"):
            break
    return slskd(request_, "searches/%s/responses" % created["id"])


def enqueue(env: Env, track: Track, found: Candidate, now: float) -> Pending:
    """Asks slskd to download one file, and returns the pending record for it."""
    slskd(
        env.request,
        "transfers/downloads/%s" % urllib.parse.quote(found.username),
        method="POST",
        data=[{"filename": found.filename, "size": found.size}],
    )
    return Pending(
        track, str(local_path(env.downloads_dir, found.filename)), found.size, now
    )


def import_track(request_: Request, pending: Pending) -> tuple[str, int]:
    """Imports one arrived file onto its track.

    The album's monitored release is read again first, because Lidarr may have moved the album
    to another release since the download started, and the file goes onto `current_track`.
    The file is deleted and nothing is imported when there is no such track, as when the track
    has a file by now. It is also deleted when Lidarr's manual-import view of its folder lists
    no row for it, or when `tags_agree` refuses the row's tag match. The file stays in place
    when Lidarr answers 404 for the album, because an album that is gone can take no file.

    Returns:
        What happened, for the log, and the id of the track the file was for.

    Raises:
        urllib.error.HTTPError: Lidarr refused any other read, or the import command.
    """
    headers = {"X-Api-Key": LIDARR_API_KEY}
    path = Path(pending.path)
    old = pending.track
    try:
        found = request_(
            "%s/api/v1/album/%d" % (LIDARR_URL, old.album_id), headers=headers
        )
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        e.close()
        return (
            "dropped %s and left the file: album %d is gone from Lidarr"
            % (path.name, old.album_id),
            old.id,
        )
    album = Album(old.album_id, old.artist_id, old.artist, monitored_release(found))
    track = current_track(old, missing_tracks(request_, album))
    if track is None:
        path.unlink(missing_ok=True)
        return (
            "deleted %s: album %d's monitored release has no file-less track %s"
            % (path.name, old.album_id, old.title),
            old.id,
        )
    rows = request_(
        "%s/api/v1/manualimport?folder=%s&filterExistingFiles=true&replaceExistingFiles=false"
        % (LIDARR_URL, urllib.parse.quote(str(path.parent))),
        headers=headers,
        timeout=60,
    )
    if not isinstance(rows, list):
        raise ValueError("Lidarr's manualimport answered no list")
    row = next((r for r in rows if r.get("path") == str(path)), None)
    matched = [
        TagMatch(t["id"], t.get("title") or "", t.get("foreignRecordingId") or "")
        for t in (row or {}).get("tracks") or []
    ]
    if row is None or not tags_agree(matched, track):
        path.unlink(missing_ok=True)
        return (
            "deleted %s: Lidarr's tags match %s, not %s"
            % (path.name, [t.title for t in matched] or "no track", track.title),
            track.id,
        )
    request_(
        LIDARR_URL + "/api/v1/command",
        method="POST",
        headers=headers,
        data={
            "name": "ManualImport",
            "importMode": "move",
            "replaceExistingFiles": False,
            "files": [
                {
                    "path": str(path),
                    "artistId": track.artist_id,
                    "albumId": track.album_id,
                    "albumReleaseId": track.release_id,
                    "trackIds": [track.id],
                    "quality": row["quality"],
                    "indexerFlags": 0,
                    "disableReleaseSwitching": True,
                }
            ],
        },
    )
    return (
        "imported %s onto track %d of album %d" % (path.name, track.id, track.album_id),
        track.id,
    )


def settle_pending(request_: Request, state: State, now: float) -> list[str]:
    """Imports the downloads that have arrived and drops the ones that never will.

    An arrived download whose import gets an HTTP error or a timeout stays pending, however
    long that lasts, and the downloads after it still settle.

    Raises:
        urllib.error.URLError: Lidarr could not be reached at all.
    """
    notes, still = [], []
    for p in state.pending:
        path = Path(p.path)
        if path.is_file() and path.stat().st_size == p.size:
            try:
                note, track_id = import_track(request_, p)
            except (urllib.error.HTTPError, TimeoutError) as e:
                if isinstance(e, urllib.error.HTTPError):
                    e.close()
                notes.append("kept %s to import later: %s" % (path.name, e))
                still.append(p)
                continue
            notes.append(note)
            back_off(track_id, state, now)
        elif now - p.enqueued > PENDING_TIMEOUT:
            notes.append("gave up waiting for %s" % path.name)
            back_off(p.track.id, state, now)
        else:
            still.append(p)
    state.pending = still
    return notes


def cycle(env: Env, state: State, now: float, first_run: bool) -> str:
    """One pass: settle arrived downloads, then search up to the budget. Returns a summary.

    An album whose tracks Lidarr cannot list is skipped and takes the last turn, so it never
    holds up the albums behind it. Such reads share the search budget, which bounds the time a
    cycle can spend waiting on timeouts.
    """
    request_ = env.request
    for note in settle_pending(request_, state, now):
        log(note)
    page = request_(
        "%s/api/v1/wanted/missing?page=1&pageSize=%d&monitored=true&includeArtist=true"
        % (LIDARR_URL, PAGE_SIZE),
        headers={"X-Api-Key": LIDARR_API_KEY},
    )
    albums = stuck_albums(parse_albums(page), state, now, first_run)
    albums.sort(key=lambda a: state.album_turn.get(str(a.id), 0))
    in_flight = {p.track.id for p in state.pending}
    searched = matched = unread = 0
    notes = []
    for album in albums:
        if searched + unread >= SEARCHES_PER_CYCLE:
            break
        try:
            tracks = missing_tracks(request_, album)
        except (urllib.error.HTTPError, TimeoutError) as e:
            if isinstance(e, urllib.error.HTTPError):
                e.close()
            log("skipped album %d, its tracks could not be read: %s" % (album.id, e))
            state.album_turn[str(album.id)] = now
            unread += 1
            continue
        track = next(
            (t for t in tracks if t.id not in in_flight and due(t.id, state, now)),
            None,
        )
        if track is None:
            continue
        state.album_turn[str(album.id)] = now
        searched += 1
        found = choose_file(track, search(env, track))
        if found is None:
            back_off(track.id, state, now)
            continue
        matched += 1
        notes.append(
            "%s %s for %s - %s from %s"
            % (
                "WOULD fetch" if env.dry_run else "fetching",
                found.filename,
                track.artist,
                track.title,
                found.username,
            )
        )
        if env.dry_run:
            back_off(track.id, state, now)
            continue
        try:
            state.pending.append(enqueue(env, track, found, now))
        except urllib.error.HTTPError as e:
            e.close()
            notes.append("could not enqueue it from %s: %s" % (found.username, e))
            back_off(track.id, state, now)
    for note in notes:
        log(note)
    return "track-fetch: %d stuck albums, %d searched, %d matched, %d in flight" % (
        len(albums),
        searched,
        matched,
        len(state.pending),
    )


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parses the flags, exiting non-zero on an unknown one."""
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").strip().split("\n\n")[0], allow_abbrev=False
    )
    parser.add_argument(
        "--once", action="store_true", help="run a single cycle and exit"
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> None:
    """Runs a cycle every `INTERVAL` seconds, or once with `--once`, and never raises."""
    once = parse_args(argv).once
    log("track-fetch starting (interval=%ss, dry_run=%s)" % (INTERVAL, DRY_RUN))
    while True:
        # Ahead of the cycle, so a Lidarr outage does not stop it.
        sweep(DOWNLOADS_DIR, DRY_RUN, log)
        state = None
        try:
            saved = load_state(STATE_FILE)
            state = saved or State()
            log(cycle(Env(), state, time.time(), saved is None))
        except Disconnected:
            log("track-fetch: slskd is not connected to Soulseek; skipping this cycle")
        except Exception as e:  # a failed cycle is logged, and the next one runs
            log("track-fetch: cycle failed: %s: %s" % (type(e).__name__, e))
        try:
            # Saved after a failed cycle too, so a download enqueued before it is not lost.
            if state is not None:
                save_state(STATE_FILE, state)
        except OSError as e:
            log("track-fetch: could not save state: %s" % e)
        HEARTBEAT_FILE.touch()
        if once:
            return
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main(sys.argv[1:])
