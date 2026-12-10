"""Declare Lidarr's quality profiles and its release profile instead of leaving them as UI state.

WHY THIS EXISTS. A quality profile is a row in `lidarr.db` on the `lidarr-config` claim, so a
Longhorn revert past its creation, or a recreated claim, drops it silently. This script makes
the cluster hold the two quality profiles and the one release profile the repo declares.

IT ADOPTS BY NAME AND NEVER DELETES. Lidarr ships `Any`, `Lossless` and `Standard`. A declared
profile whose name matches a live one is updated in place, so the shipped `Lossless` and
`Standard` are adopted rather than duplicated. A name that matches nothing is created from
`GET /api/v1/qualityprofile/schema`. A live profile that no declaration names, `Any` included,
is left alone.

WHAT IT DECLARES. For each profile: `upgradeAllowed`, `cutoff`, and which qualities are
allowed, named by Lidarr's own quality names (`MP3-320`, `FLAC`). A name the app does not carry
fails the run, because a typo would otherwise leave that quality unallowed with no symptom.

WHY IT FLATTENS GROUPS. Lidarr's default profile groups qualities (`High Quality Lossy` holds
MP3-320, MP3-VBR-V0, AAC-VBR, AAC-320 and three Vorbis tiers) and `allowed` belongs to the
group, so "MP3-320 but not AAC-320" cannot be said while they share one. The declared body
holds every quality as its own item, in the order the app returned them, which is the order
that ranks them for grabs and upgrades. A group's id and name are dropped; no quality is.
A profile's `fallback` qualities are the one exception to the app's order: they move to just
below its lowest allowed quality, so Lidarr takes one only when nothing else qualifies.

WHAT IT LEAVES ALONE. `minFormatScore`, `cutoffFormatScore` and `formatItems` keep whatever
the returned body holds, because the update merges into that body rather than building one.

THE RELEASE PROFILE. Lidarr's parser reads a Dolby Atmos E-AC3 release as `MP3-320`, so no
quality profile can refuse one. A release profile that ignores the declared terms can, for
every artist and every indexer. A release profile has no name, so the seed's profile carries
`OWNER_TERM` among its ignored terms, a regex that matches no title. The script adopts the one
live profile holding it, whatever its other terms, and fails the run when two do. It sets
`enabled` and `ignored` on that profile and leaves `required`, `tags` and `indexerId` alone.
With no match it creates one with no required term, no tag and indexer 0, which means all.

THE ALBUM RELEASES. Lidarr tracks one release of each album, and counts the album missing
until every track of that release has a file. For each album the role lists, by MusicBrainz
id, the script monitors the listed release and unmonitors the album's others. An album the
library no longer holds is skipped, because which albums are wanted is the operator's choice
in the UI. A listed release the album does not carry fails the run.

THE UNMAPPED FILES. A release switch leaves the files of the old release unmapped, and Lidarr
sets the album's `anyReleaseOk` false, so a rescan never maps a file whose tags name a sibling
edition, and Lidarr unmaps them only on the folder rescan it queues after the switch. So
after a run switches any release, the script waits up to `RESCAN_WAIT` for Lidarr's
rescans to finish. Then, on every run, it reads Lidarr's unmapped files, scans each listed
album's artist folder that holds one, and pairs each file Lidarr matched to the album with a track of
the declared release that has no file, by recording and then by title. It imports the pairs
with Lidarr's `ManualImport` command, pinned to the declared release with
`disableReleaseSwitching`, because an unpinned import switches the album to the release the
tags match. A file that pairs with no empty track stays unmapped.

WHERE THE SECRET COMES FROM. `LIDARR_API_KEY` in the process environment, set by the seed Job
from the `lidarr-exportarr` Secret. Nothing here prints a field value: the output is one line
per profile naming the decision.

RUN IT: the seed Job invokes it with no arguments. Every request goes through
`flux_job_connect.open_url`, the helper the Job census requires of a script Flux runs. A hand
run sets `PYTHONPATH=scripts/renderer/job_files` for that helper. Nothing runs at import.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
from dataclasses import dataclass

from flux_job_connect import Request, open_url

API_PATH = "/api/v1"
HTTP_TIMEOUT = 30
# Lidarr reads every unmapped file's tags to build the manual-import view of a folder.
MANUAL_IMPORT_TIMEOUT = 60
# How long the seed waits for the rescan Lidarr queues after a release switch, and how often
# it asks. The Job's 540s deadline holds this beside the profile, album and import calls.
RESCAN_WAIT = 240
RESCAN_POLL = 2
# Lidarr's states for a command that has not finished.
UNFINISHED = frozenset({"queued", "started"})
# `(?!)` never matches, so this term rejects no release.
OWNER_TERM = "/(?!)homelab-seed/"


class SeedError(Exception):
    """A condition the caller must fail on rather than report as configured."""


def deep_copy(body: dict) -> dict:
    """An independent copy of a JSON body, by a round trip; the Job census admits no `copy`."""
    return json.loads(json.dumps(body))


def flat_items(items: list[dict]) -> list[dict]:
    """Every quality of a profile as its own item, in the order the app listed them.

    A group contributes its children where it stood, without its `id` or `name`.
    """
    flat = []
    for item in items:
        for leaf in item.get("items") or [item]:
            flat.append(deep_copy(leaf))
    return flat


def declared_body(
    existing: dict,
    *,
    name: str,
    allowed: list[str],
    cutoff: str,
    upgrade_allowed: bool,
    fallback: list[str] | None = None,
) -> dict:
    """`existing` with everything this role declares applied, as a new dict.

    A deep copy merged into, never a body built from scratch: the API rejects a PUT missing a
    custom format, and a body assembled here would drop the scores the app holds.

    Args:
        existing: The live profile, or the app's schema for a new one.
        name: The profile's name.
        allowed: The qualities it allows, kept in the app's ranking.
        cutoff: The allowed or fallback quality an upgrade stops at. A fallback cutoff is the
            lowest rank, so every allowed quality meets it.
        upgrade_allowed: Whether Lidarr upgrades a file below the cutoff.
        fallback: Qualities it also allows, ranked below every quality in `allowed`, so
            Lidarr grabs one only when no allowed release qualifies and upgrades away from it.
    """
    fallback = fallback or []
    items = flat_items(existing.get("items") or [])
    by_name = {item["quality"]["name"]: item for item in items}
    unknown = sorted((set(allowed) | set(fallback)) - by_name.keys())
    if unknown:
        raise SeedError(
            f"{name!r}: quality name(s) {unknown} are not ones the app carries — "
            f"known: {sorted(by_name)}"
        )
    if set(allowed) & set(fallback):
        raise SeedError(
            f"{name!r}: {sorted(set(allowed) & set(fallback))} cannot be both allowed "
            f"and a fallback"
        )

    if cutoff not in allowed + fallback:
        raise SeedError(
            f"{name!r}: the cutoff {cutoff!r} is not among its allowed or fallback qualities"
        )

    for item in items:
        item["allowed"] = item["quality"]["name"] in allowed + fallback
    ranked = [i for i in items if i["quality"]["name"] not in fallback]
    lowest = next((n for n, i in enumerate(ranked) if i["allowed"]), len(ranked))
    lows = [i for i in items if i["quality"]["name"] in fallback]
    items = ranked[:lowest] + lows + ranked[lowest:]
    body = deep_copy(existing)
    body["name"] = name
    body["items"] = items
    body["cutoff"] = by_name[cutoff]["quality"]["id"]
    body["upgradeAllowed"] = upgrade_allowed
    return body


def needs_update(existing: dict, desired: dict) -> bool:
    """True when the live profile is not already exactly what we declare.

    Compares parsed documents, not text: the API serialises its own key order.
    """
    return existing != desired


def declared_album(existing: dict, release: str) -> dict:
    """`existing` with `release`, a MusicBrainz release id, its only monitored release."""
    body = deep_copy(existing)
    releases = body.get("releases") or []
    if release not in {r["foreignReleaseId"] for r in releases}:
        raise SeedError(
            f"album {existing.get('title')!r} carries no release {release!r}"
        )
    for r in releases:
        r["monitored"] = r["foreignReleaseId"] == release
    return body


@dataclass(frozen=True)
class FolderFile:
    """One unmapped file in Lidarr's manual-import view of a folder, as its tags matched.

    Attributes:
        path: The file's path in Lidarr's pod.
        album_id: The album Lidarr matched it to, or None.
        recording: The MusicBrainz recording of the track it matched, or None.
        title: That track's title, folded by `title_key`.
        quality: Lidarr's quality object for the file, handed back to the import unread.
        indexer_flags: Lidarr's indexer flags for the file.
    """

    path: str
    album_id: int | None
    recording: str | None
    title: str
    quality: dict
    indexer_flags: int


@dataclass(frozen=True)
class TrackedAlbum:
    """A listed album in the library, as the import of its unmapped files reads it.

    Attributes:
        title: The album's title in `lidarr_album_releases`, for the log.
        id: Lidarr's id for the album.
        artist_id: Lidarr's id for its artist.
        release_id: Lidarr's id for its monitored release.
    """

    title: str
    id: int
    artist_id: int
    release_id: int


@dataclass(frozen=True)
class ReleaseTrack:
    """One track of an album release, from Lidarr's `track?albumReleaseId=`."""

    id: int
    recording: str
    title: str
    has_file: bool


def title_key(title: str) -> str:
    """`title` folded to lowercase letters and digits, so punctuation and spacing never differ."""
    return "".join(c for c in title.casefold() if c.isalnum())


def parse_folder_files(rows: object, unmapped: set[str]) -> list[FolderFile]:
    """The rows of a manual-import view whose path Lidarr lists in `unmapped`, one per path.

    A path listed in rows naming different albums is dropped, because which album it
    belongs to would be a guess.

    Raises:
        SeedError: The answer is not a list.
    """
    if not isinstance(rows, list):
        raise SeedError("GET manualimport answered no list")
    by_path: dict[str, list[FolderFile]] = {}
    for row in rows:
        if row["path"] not in unmapped:
            continue
        track = next(iter(row.get("tracks") or []), {})
        by_path.setdefault(row["path"], []).append(
            FolderFile(
                path=row["path"],
                album_id=(row.get("album") or {}).get("id"),
                recording=track.get("foreignRecordingId"),
                title=title_key(track.get("title") or ""),
                quality=row["quality"],
                indexer_flags=row.get("indexerFlags", 0),
            )
        )
    return [
        found[0] for found in by_path.values() if len({f.album_id for f in found}) == 1
    ]


def parse_release_tracks(rows: object) -> list[ReleaseTrack]:
    """A release's tracks from Lidarr's `track?albumReleaseId=`.

    Raises:
        SeedError: The answer is not a list.
    """
    if not isinstance(rows, list):
        raise SeedError("GET track answered no list")
    return [
        ReleaseTrack(
            t["id"], t["foreignRecordingId"], title_key(t["title"]), bool(t["hasFile"])
        )
        for t in rows
    ]


def release_imports(
    album_id: int, files: list[FolderFile], tracks: list[ReleaseTrack]
) -> list[tuple[FolderFile, int]]:
    """Pairs each file Lidarr matched to `album_id` with a track of `tracks` that has no file.

    A file pairs with the empty track of its recording, failing that of its title, because
    MusicBrainz can give one song a different recording on each edition. A file whose recording
    is on the release never pairs by title, so a song the library already holds stays
    unmapped. Each track takes one file.

    Returns:
        (file, track id) pairs, for files the caller imports onto the release of `tracks`.
    """
    recordings = {t.recording for t in tracks}
    unused = [f for f in files if f.album_id == album_id]
    empty = [t for t in tracks if not t.has_file]
    pairs = []
    for track in list(empty):
        match = next((f for f in unused if f.recording == track.recording), None)
        if match is not None:
            unused.remove(match)
            empty.remove(track)
            pairs.append((match, track.id))
    unused = [f for f in unused if f.recording not in recordings]
    for track in empty:
        match = next((f for f in unused if f.title and f.title == track.title), None)
        if match is not None:
            unused.remove(match)
            pairs.append((match, track.id))
    return pairs


def find_profile(profiles: list[dict], name: str) -> dict | None:
    """The live profile carrying `name`, or None."""
    for entry in profiles:
        if entry.get("name") == name:
            return entry
    return None


def find_release_profile(profiles: list[dict]) -> dict | None:
    """The one live release profile carrying `OWNER_TERM`, or None.

    Raises:
        SeedError: two live profiles carry it, so which one the seed owns would be a guess.
    """
    matches = [p for p in profiles if OWNER_TERM in (p.get("ignored") or [])]
    if len(matches) > 1:
        ids = sorted(p["id"] for p in matches)
        raise SeedError(
            f"release profiles {ids} each carry {OWNER_TERM!r}; "
            "delete all but one in the UI"
        )
    return matches[0] if matches else None


def declared_release_profile(existing: dict | None, ignored: list[str]) -> dict:
    """`existing` enabled and ignoring exactly `ignored` plus `OWNER_TERM`, or a new one that does.

    Raises:
        SeedError: `ignored` is empty, which Lidarr's validator rejects.
    """
    if not ignored:
        raise SeedError("the release profile declares no ignored term")
    base = (
        deep_copy(existing)
        if existing is not None
        else {"required": [], "indexerId": 0, "tags": []}
    )
    return {**base, "enabled": True, "ignored": [*ignored, OWNER_TERM]}


def request(
    base_url: str,
    api_key: str,
    path: str,
    method: str = "GET",
    body: dict | None = None,
    timeout: int = HTTP_TIMEOUT,
) -> object:
    """One Lidarr API call. The key travels as a header, never in the URL."""
    url = f"{base_url}{API_PATH}/{path.lstrip('/')}"
    data = json.dumps(body).encode() if body is not None else None
    req = Request(url, data=data, method=method)
    req.add_header("X-Api-Key", api_key)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with open_url(req, timeout=timeout) as resp:
            raw = resp.read().decode()
    except urllib.error.HTTPError as exc:
        # The app answers a rejected profile with a JSON body naming the field.
        raise SeedError(
            f"{method} {path} returned HTTP {exc.code}: {exc.read().decode()[:500]}"
        ) from exc
    except OSError as exc:
        raise SeedError(f"{method} {path} could not reach the app: {exc}") from exc
    return json.loads(raw) if raw.strip() else None


def put_declared(
    base_url: str,
    api_key: str,
    resource: str,
    label: str,
    existing: dict | None,
    desired: dict,
) -> None:
    """Creates `desired` at `resource`, or updates `existing` to it when they differ.

    Prints one line naming `label` and what happened.
    """
    if existing is None:
        request(base_url, api_key, resource, method="POST", body=desired)
        print(f"lidarr: {label} created")
    elif needs_update(existing, desired):
        request(
            base_url,
            api_key,
            f"{resource}/{existing['id']}",
            method="PUT",
            body=desired,
        )
        print(f"lidarr: {label} updated")
    else:
        print(f"lidarr: {label} already declares this spec — no change")


def import_unmapped(
    base_url: str, api_key: str, album: TrackedAlbum, unmapped: set[str]
) -> None:
    """Imports the unmapped files Lidarr matched to `album` onto its monitored release.

    The import is pinned to that release, so Lidarr cannot switch the album to the release a
    file's tags match. Prints one line when it queues an import.
    """
    artist = request(base_url, api_key, f"artist/{album.artist_id}")
    if not isinstance(artist, dict):
        raise SeedError(f"GET artist for {album.title!r} answered no object")
    folder = artist["path"].rstrip("/")
    if not any(p.startswith(folder + "/") for p in unmapped):
        return
    files = parse_folder_files(
        request(
            base_url,
            api_key,
            f"manualimport?folder={urllib.parse.quote(folder)}"
            "&filterExistingFiles=true&replaceExistingFiles=false",
            timeout=MANUAL_IMPORT_TIMEOUT,
        ),
        unmapped,
    )
    tracks = parse_release_tracks(
        request(base_url, api_key, f"track?albumReleaseId={album.release_id}")
    )
    pairs = release_imports(album.id, files, tracks)
    if not pairs:
        return
    request(
        base_url,
        api_key,
        "command",
        method="POST",
        body={
            "name": "ManualImport",
            "importMode": "auto",
            "replaceExistingFiles": False,
            "files": [
                {
                    "path": f.path,
                    "artistId": album.artist_id,
                    "albumId": album.id,
                    "albumReleaseId": album.release_id,
                    "trackIds": [track_id],
                    "quality": f.quality,
                    "indexerFlags": f.indexer_flags,
                    "disableReleaseSwitching": True,
                }
                for f, track_id in pairs
            ],
        },
    )
    print(
        f"lidarr: album {album.title!r} queued an import of {len(pairs)} unmapped file(s) "
        "onto its declared release"
    )


def declare_album_releases(
    base_url: str, api_key: str, album_releases: list[dict]
) -> tuple[list[TrackedAlbum], bool]:
    """Makes each listed album in the library track only its declared release.

    Prints one line per listed album.

    Returns:
        The listed albums in the library, and whether any release was switched.
    """
    tracked = []
    switched = False
    for spec in album_releases:
        found = request(base_url, api_key, f"album?foreignAlbumId={spec['album']}")
        if not isinstance(found, list):
            raise SeedError(f"GET album for {spec['title']!r} answered no list")
        if not found:
            print(f"lidarr: album {spec['title']!r} is not in the library — skipped")
            continue
        existing = found[0]
        desired = declared_album(existing, spec["release"])
        if needs_update(existing, desired):
            request(
                base_url, api_key, f"album/{existing['id']}", method="PUT", body=desired
            )
            switched = True
            print(f"lidarr: album {spec['title']!r} now tracks its declared release")
        else:
            print(
                f"lidarr: album {spec['title']!r} already tracks its declared release"
            )
        tracked.append(
            TrackedAlbum(
                title=spec["title"],
                id=desired["id"],
                artist_id=desired["artistId"],
                release_id=next(r["id"] for r in desired["releases"] if r["monitored"]),
            )
        )
    return tracked, switched


def rescan_unfinished(commands: object) -> bool:
    """Whether Lidarr's `command` list holds a `RescanFolders` that has not finished.

    Raises:
        SeedError: The answer is not a list.
    """
    if not isinstance(commands, list):
        raise SeedError("GET command answered no list")
    return any(
        c.get("name") == "RescanFolders" and c.get("status") in UNFINISHED
        for c in commands
    )


def wait_for_rescans(base_url: str, api_key: str) -> bool:
    """Waits up to `RESCAN_WAIT` for Lidarr's folder rescans; True once none is unfinished."""
    deadline = time.monotonic() + RESCAN_WAIT
    while rescan_unfinished(request(base_url, api_key, "command")):
        if time.monotonic() >= deadline:
            return False
        time.sleep(RESCAN_POLL)
    return True


def env_or_fail(key: str) -> str:
    """A required environment value, absent or empty both failing the run."""
    if key not in os.environ:
        raise SeedError(f"{key} is not in this process's environment")
    value = os.environ[key].strip()
    if not value:
        raise SeedError(f"{key} is empty")
    return value


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0]).parse_args(
        argv
    )
    base_url = env_or_fail("LIDARR_URL").rstrip("/")
    api_key = env_or_fail("LIDARR_API_KEY")
    declared = json.loads(env_or_fail("LIDARR_QUALITY_PROFILES"))
    ignored_terms = json.loads(env_or_fail("LIDARR_RELEASE_IGNORED_TERMS"))
    album_releases = json.loads(env_or_fail("LIDARR_ALBUM_RELEASES"))

    live = request(base_url, api_key, "qualityprofile")
    if not isinstance(live, list):
        raise SeedError("GET qualityprofile answered no list")
    for spec in declared:
        existing = find_profile(live, spec["name"])
        base = existing or request(base_url, api_key, "qualityprofile/schema")
        if not isinstance(base, dict):
            raise SeedError("GET qualityprofile/schema answered no object")
        desired = declared_body(
            base,
            name=spec["name"],
            allowed=spec["allowed"],
            cutoff=spec["cutoff"],
            upgrade_allowed=spec["upgrade_allowed"],
            fallback=spec.get("fallback"),
        )
        put_declared(
            base_url,
            api_key,
            "qualityprofile",
            f"quality profile {spec['name']!r}",
            existing,
            desired,
        )

    live_release = request(base_url, api_key, "releaseprofile")
    if not isinstance(live_release, list):
        raise SeedError("GET releaseprofile answered no list")
    existing = find_release_profile(live_release)
    desired = declared_release_profile(existing, ignored_terms)
    put_declared(
        base_url, api_key, "releaseprofile", "release profile", existing, desired
    )

    tracked, switched = declare_album_releases(base_url, api_key, album_releases)
    if switched and not wait_for_rescans(base_url, api_key):
        print(
            f"lidarr: Lidarr's rescan outlasted {RESCAN_WAIT}s — files it has not "
            "unmapped yet wait for the next seed run"
        )
    found_unmapped = request(base_url, api_key, "trackfile?unmapped=true")
    if not isinstance(found_unmapped, list):
        raise SeedError("GET trackfile answered no list")
    unmapped = {f["path"] for f in found_unmapped}
    if unmapped:
        for album in tracked:
            import_unmapped(base_url, api_key, album, unmapped)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SeedError as exc:
        sys.exit(f"seed_lidarr_quality_profiles: {exc}")
