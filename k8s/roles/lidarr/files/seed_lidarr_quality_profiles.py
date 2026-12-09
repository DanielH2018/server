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
import urllib.error

from flux_job_connect import Request, open_url

API_PATH = "/api/v1"
HTTP_TIMEOUT = 30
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
) -> object:
    """One Lidarr API call. The key travels as a header, never in the URL."""
    url = f"{base_url}{API_PATH}/{path.lstrip('/')}"
    data = json.dumps(body).encode() if body is not None else None
    req = Request(url, data=data, method=method)
    req.add_header("X-Api-Key", api_key)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with open_url(req, timeout=HTTP_TIMEOUT) as resp:
            raw = resp.read().decode()
    except urllib.error.HTTPError as exc:
        # The app answers a rejected profile with a JSON body naming the field.
        raise SeedError(
            f"{method} {path} returned HTTP {exc.code}: {exc.read().decode()[:500]}"
        ) from exc
    except OSError as exc:
        raise SeedError(f"{method} {path} could not reach the app: {exc}") from exc
    return json.loads(raw) if raw.strip() else None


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
        if existing is None:
            request(base_url, api_key, "qualityprofile", method="POST", body=desired)
            print(f"lidarr: quality profile {spec['name']!r} created")
        elif needs_update(existing, desired):
            request(
                base_url,
                api_key,
                f"qualityprofile/{existing['id']}",
                method="PUT",
                body=desired,
            )
            print(f"lidarr: quality profile {spec['name']!r} updated")
        else:
            print(
                f"lidarr: quality profile {spec['name']!r} already declares this spec — no change"
            )

    live_release = request(base_url, api_key, "releaseprofile")
    if not isinstance(live_release, list):
        raise SeedError("GET releaseprofile answered no list")
    existing = find_release_profile(live_release)
    desired = declared_release_profile(existing, ignored_terms)
    if existing is None:
        request(base_url, api_key, "releaseprofile", method="POST", body=desired)
        print("lidarr: release profile created")
    elif needs_update(existing, desired):
        request(
            base_url,
            api_key,
            f"releaseprofile/{existing['id']}",
            method="PUT",
            body=desired,
        )
        print("lidarr: release profile updated")
    else:
        print("lidarr: release profile already declares this spec — no change")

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
            print(f"lidarr: album {spec['title']!r} now tracks its declared release")
        else:
            print(
                f"lidarr: album {spec['title']!r} already tracks its declared release"
            )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SeedError as exc:
        sys.exit(f"seed_lidarr_quality_profiles: {exc}")
