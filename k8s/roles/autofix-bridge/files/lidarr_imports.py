"""Clear Lidarr's failed imports: import a download that fits one release, else blocklist it.

Lidarr's automatic import refuses a whole album when one file matches no track, when it spreads
the files across two releases, or when one track is missing, and the download then sits in its
queue as `importFailed` until someone imports it by hand. autofix.py runs this actuator each
cycle. `plan` reads one failed download's files through Lidarr's manual-import view and looks
for a release the files fit (`fit`). A fit is imported with Lidarr's `ManualImport` command,
pinned to that release. A download that fits no release is removed with a blocklist, so Lidarr
searches for another.

It acts only on a queue record whose every message is a match failure (`MATCH_FAILURES`), so a
systemic failure such as a full disk or a permission error is never blocklisted. A download for
an album that already has track files is never imported: that is an upgrade, and a failed
upgrade is blocklisted. A download Lidarr's history shows imported is dismissed, never
blocklisted.

Tests: uv run pytest k8s/roles/autofix-bridge/tests/test_lidarr_imports.py
"""

import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass

import lidarr_backlog
import lidarr_stalls
from bridge.common import sanitize

APP = "Lidarr"
FAILED_STATE = "importFailed"
QUEUE_PAGE_SIZE = 1000
# The per-file reasons Lidarr's import gives when files and release do not line up.
MATCH_FAILURES = (
    "Has unmatched tracks",
    "Has missing tracks",
    "Album match is not close enough",
    "Not an upgrade for existing track file(s)",
    "Has fewer tracks than existing release",
)
# A release this long may import with one track missing; a shorter one must be complete.
MIN_TRACKS_FOR_A_GAP = 8
# Files that match no track of the release, such as a bundled bonus song.
MAX_STRAY_FILES = 2
# Lidarr reads every file's tags to build the manual-import view: 5-7s for a 21-file album.
MANUAL_IMPORT_TIMEOUT = 60

IMPORT = "import"
BLOCKLIST = "blocklist"
DISMISS = "dismiss"

# autofix.py's `_request(url, method=, headers=, data=, timeout=)`: the parsed JSON body, or None.
Request = Callable[..., object]


@dataclass(frozen=True)
class FailedImport:
    """One Lidarr queue record whose download finished and failed to import.

    Attributes:
        queue_id: The queue record's id.
        download_id: The download client's id for it, the torrent's info-hash.
        album_id: The album Lidarr grabbed it for.
        title: The release title.
    """

    queue_id: int
    download_id: str
    album_id: int
    title: str

    @property
    def key(self) -> str:
        """The streak key, in autofix.py's `item_key` form."""
        return "%s:import:%s" % (APP, self.download_id.lower())


@dataclass(frozen=True)
class File:
    """One file of a download, as Lidarr's manual-import view reads it.

    Attributes:
        path: The file's path, as Lidarr sees it.
        quality: Lidarr's quality object for it, sent back unchanged in the import.
        indexer_flags: Lidarr's indexer flags for it.
        recording: The MusicBrainz recording Lidarr matched the file to, or None.
        title: That track's title, normalised by `normalise`, or "" when it matched none.
    """

    path: str
    quality: dict
    indexer_flags: int
    recording: str | None
    title: str


@dataclass(frozen=True)
class Track:
    """One track of a release.

    Attributes:
        id: Lidarr's track id.
        recording: The track's MusicBrainz recording.
        title: Its title, normalised by `normalise`.
        has_file: Whether the library already holds a file for it.
    """

    id: int
    recording: str
    title: str
    has_file: bool = False


@dataclass(frozen=True)
class Fit:
    """A release the download's files fit, and which track each file is.

    Attributes:
        release_id: The album release to import onto.
        tracks: (file, track id) for every file that matched a track of the release.
        missing: Tracks of the release no file covers.
        stray: Files that match no track of the release.
    """

    release_id: int
    tracks: list[tuple[File, int]]
    missing: int
    stray: int

    def describe(self) -> str:
        """The numbers behind the decision, for the action log."""
        total = len(self.tracks) + self.missing
        text = "%d of %d tracks on release %d" % (
            len(self.tracks),
            total,
            self.release_id,
        )
        if self.stray:
            text += ", %d stray file%s left" % (
                self.stray,
                "" if self.stray == 1 else "s",
            )
        return text


@dataclass(frozen=True)
class Plan:
    """What to do with one failed import, and why.

    Attributes:
        item: The failed import.
        action: `IMPORT`, `BLOCKLIST` or `DISMISS`.
        reason: The numbers or cause behind the action, for the action log.
        fit: The release to import onto, set only for `IMPORT`.
        artist_id: The album's artist, set only for `IMPORT`.
    """

    item: FailedImport
    action: str
    reason: str
    fit: Fit | None = None
    artist_id: int | None = None

    def report(self, dry_run: bool, streak: int, grace: int) -> str:
        """One action-log / Discord line for this plan."""
        done, would = VERBS[self.action]
        return "%s [%s] %s — %s (%d/%d)" % (
            would if dry_run else done,
            APP,
            sanitize(self.item.title),
            sanitize(self.reason),
            streak,
            grace,
        )


VERBS = {
    IMPORT: ("Imported", "WOULD import"),
    BLOCKLIST: ("Blocklisted + re-searched", "WOULD blocklist"),
    DISMISS: ("Dismissed", "WOULD dismiss"),
}


def is_match_failure(messages: list[str]) -> bool:
    """Whether every message is one of `MATCH_FAILURES`, and there is at least one."""
    return bool(messages) and all(m.startswith(MATCH_FAILURES) for m in messages)


def failed_imports(page: object) -> list[FailedImport]:
    """The `importFailed` records in one page of Lidarr's `queue` that failed only to match.

    Raises:
        ValueError: The answer is not a full page.
    """
    found = []
    for r in lidarr_backlog.full_records(page, "queue"):
        messages = [
            m for s in r.get("statusMessages") or [] for m in s.get("messages") or []
        ]
        if (
            r.get("trackedDownloadState") == FAILED_STATE
            and r.get("downloadId")
            and r.get("albumId") is not None
            and is_match_failure(messages)
        ):
            found.append(
                FailedImport(r["id"], r["downloadId"], r["albumId"], r["title"])
            )
    return found


def scan(request: Request, lidarr: tuple[str, str]) -> list[FailedImport]:
    """Reads Lidarr's queue and returns its failed imports that failed only to match.

    Raises:
        ValueError: Lidarr answered a shape its API never sends.
    """
    url, key = lidarr
    return failed_imports(
        request(
            "%s/api/v1/queue?page=1&pageSize=%d" % (url, QUEUE_PAGE_SIZE),
            headers={"X-Api-Key": key},
        )
    )


def normalise(title: str) -> str:
    """`title` folded to lowercase letters and digits, so punctuation and spacing never differ."""
    return "".join(c for c in title.casefold() if c.isalnum())


def parse_files(rows: object) -> list[File]:
    """Files from Lidarr's manual-import view of one download.

    Raises:
        ValueError: The answer is not a list of rows.
    """
    if not isinstance(rows, list):
        raise ValueError("Lidarr's manualimport answered no list")
    files = []
    for row in rows:
        track = next(iter(row.get("tracks") or []), {})
        files.append(
            File(
                path=row["path"],
                quality=row["quality"],
                indexer_flags=row.get("indexerFlags", 0),
                recording=track.get("foreignRecordingId"),
                title=normalise(track.get("title") or ""),
            )
        )
    return files


def parse_tracks(rows: object) -> list[Track]:
    """A release's tracks from Lidarr's `track?albumReleaseId=`.

    Raises:
        ValueError: The answer is not a list of rows.
    """
    if not isinstance(rows, list):
        raise ValueError("Lidarr's track answered no list")
    return [
        Track(
            t["id"],
            t["foreignRecordingId"],
            normalise(t["title"]),
            bool(t.get("hasFile")),
        )
        for t in rows
    ]


def _match(
    files: list[File], tracks: list[Track]
) -> tuple[list[tuple[File, int]], list[File]]:
    """Pairs files with tracks by recording, then the rest by title; returns (pairs, unused)."""
    unused = list(files)
    pairs = []
    open_tracks = []
    for track in tracks:
        match = next((f for f in unused if f.recording == track.recording), None)
        if match is None:
            open_tracks.append(track)
        else:
            unused.remove(match)
            pairs.append((match, track.id))
    # MusicBrainz can give one song a different recording on each release of an album.
    for track in open_tracks:
        match = next((f for f in unused if f.title and f.title == track.title), None)
        if match is not None:
            unused.remove(match)
            pairs.append((match, track.id))
    return pairs, unused


def fit(files: list[File], releases: dict[int, list[Track]]) -> Fit | None:
    """The release the files cover best, or None when none is covered closely enough.

    A file covers a track with the same recording, or failing that the same title. A release
    fits when the files cover every track, or every track but one of a release of at least
    `MIN_TRACKS_FOR_A_GAP`, and no more than `MAX_STRAY_FILES` files are left over. A track the
    library already holds counts as covered, and its file is never imported again. Among the
    releases that fit, the fewest missing tracks win, then the fewest stray files.
    """
    fits = []
    for release_id, tracks in releases.items():
        matched, unused = _match(files, tracks)
        held = {t.id for t in tracks if t.has_file}
        covered = {track_id for _, track_id in matched} | held
        missing = len(tracks) - len(covered)
        allowed = 1 if len(tracks) >= MIN_TRACKS_FOR_A_GAP else 0
        new = [(f, track_id) for f, track_id in matched if track_id not in held]
        if new and missing <= allowed and len(unused) <= MAX_STRAY_FILES:
            fits.append(Fit(release_id, new, missing, len(unused)))
    return min(fits, key=lambda f: (f.missing, f.stray), default=None)


def plan(request: Request, lidarr: tuple[str, str], item: FailedImport) -> Plan:
    """Reads the download's history, the album and the files, and decides what to do.

    Raises:
        ValueError: Lidarr answered a shape its API never sends.
    """
    url, key = lidarr
    headers = {"X-Api-Key": key}
    history = request(
        "%s/api/v1/history?downloadId=%s&pageSize=%d"
        % (url, urllib.parse.quote(item.download_id), QUEUE_PAGE_SIZE),
        headers=headers,
    )
    events = lidarr_backlog.full_records(history, "history")
    if any(e.get("eventType") == "trackFileImported" for e in events):
        return Plan(item, DISMISS, "its files were imported")
    album = request("%s/api/v1/album/%d" % (url, item.album_id), headers=headers)
    if not isinstance(album, dict):
        raise ValueError("Lidarr's album answered no object")
    stats = album.get("statistics") or {}
    if (
        stats.get("trackCount")
        and stats.get("trackFileCount", 0) >= stats["trackCount"]
    ):
        return Plan(
            item, BLOCKLIST, "album is already complete, so this was a failed upgrade"
        )
    files = parse_files(
        request(
            "%s/api/v1/manualimport?downloadId=%s&filterExistingFiles=true"
            "&replaceExistingFiles=false" % (url, urllib.parse.quote(item.download_id)),
            headers=headers,
            timeout=MANUAL_IMPORT_TIMEOUT,
        )
    )
    matched = sum(1 for f in files if f.recording)
    releases = {}
    for release in album["releases"]:
        if not len(files) - MAX_STRAY_FILES <= release["trackCount"] <= matched + 1:
            continue
        releases[release["id"]] = parse_tracks(
            request(
                "%s/api/v1/track?albumReleaseId=%d" % (url, release["id"]),
                headers=headers,
            )
        )
    found = fit(files, releases)
    if found is None:
        return Plan(item, BLOCKLIST, "no release fits its %d matched files" % matched)
    return Plan(item, IMPORT, found.describe(), found, album["artistId"])


def carry_out(request: Request, lidarr: tuple[str, str], decision: Plan) -> None:
    """Imports, dismisses or blocklists `decision`'s item, as its action says."""
    if decision.fit is not None and decision.artist_id is not None:
        _import(request, lidarr, decision.item, decision.fit, decision.artist_id)
    elif decision.action == DISMISS:
        _dismiss(request, lidarr, decision.item.queue_id)
    else:
        lidarr_stalls.remove(request, lidarr, decision.item.queue_id)


def _import(
    request: Request,
    lidarr: tuple[str, str],
    item: FailedImport,
    found: Fit,
    artist_id: int,
) -> None:
    """Imports `found`'s files onto its release with Lidarr's `ManualImport` command."""
    url, key = lidarr
    files = [
        {
            "path": f.path,
            "artistId": artist_id,
            "albumId": item.album_id,
            "albumReleaseId": found.release_id,
            "trackIds": [track_id],
            "quality": f.quality,
            "indexerFlags": f.indexer_flags,
            "downloadId": item.download_id,
            "disableReleaseSwitching": True,
        }
        for f, track_id in found.tracks
    ]
    request(
        "%s/api/v1/command" % url,
        method="POST",
        headers={"X-Api-Key": key},
        data={
            "name": "ManualImport",
            "files": files,
            "importMode": "auto",
            "replaceExistingFiles": False,
        },
    )


def _dismiss(request: Request, lidarr: tuple[str, str], queue_id: int) -> None:
    """Drops a queue record and leaves its download in the client, with no blocklist or search."""
    url, key = lidarr
    query = urllib.parse.urlencode(
        {"removeFromClient": "false", "blocklist": "false", "skipRedownload": "true"}
    )
    request(
        "%s/api/v1/queue/bulk?%s" % (url, query),
        method="DELETE",
        headers={"X-Api-Key": key},
        data={"ids": [queue_id]},
    )
