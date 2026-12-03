"""sonarr's verify Job: prove the library resolves inside sonarr's pod, read through its API.

`templates/verify/job.yaml.j2` holds the Job, and the renderer emits it into `sonarr-verify`
(target slice D5, *A verify conversion lands as inert code*). It carries the same predicates as
the two Ansible asserts it replaced, "Fail if a root folder does not resolve inside the pod" and
"Fail if the cluster library is not intact", which sonarr's flip (D5.20) deleted with their API
reads. Sonarr answers both from its own
pod, so unlike tdarr's Job this one checks the live pod and not a copy of its wiring.

A third check, `check_janitorr`, sends the reads janitorr's deletion pass sends and holds each
answer to the fields janitorr parses. janitorr deletes live while upstream does not support
Sonarr v5, and this Job runs on every sonarr bump, so a bump that breaks janitorr's reads fails
here before janitorr's next pass. `SERIES_FIELDS` and its siblings copy the fields janitorr's
Sonarr classes parse as of its v2.1.0 release; a janitorr bump re-reads them.

Inputs come from the Job's environment: `SONARR_URL`, the Service's in-cluster address, and
`SONARR_API_KEY`. `SONARR_DEPLOYMENT_DIGEST8` is in the spec only to rename the Job, and the
script prints it. Nothing here prints the key, which travels as a header. The first connection
goes through `flux_job_connect.open_url`, which retries a refusal while kube-router learns the
new pod's address. Exit 0 when every check passes, 1 when one fails, naming it.

Run: python3 sonarr_verify.py (in the Job; it takes no arguments but --help)
     uv run pytest k8s/roles/sonarr/tests/test_sonarr_verify.py
"""

import json
import sys
import urllib.error
from datetime import datetime
from collections.abc import Mapping

from flux_job_connect import Request, open_url
from flux_job_verify import Failed, main

# The socket timeout of each API read, in seconds.
TIMEOUT = 30
GIB = 1073741824
# The name each type `json.loads` returns goes by in a failure message.
TYPE_NAMES: dict[type, str] = {
    bool: "bool",
    int: "int",
    float: "float",
    str: "str",
    list: "list",
    dict: "dict",
    type(None): "null",
}


def read(base_url: str, api_key: str, path: str, kind: type = list):
    """GET `/api/v3/<path>` and return the JSON sonarr answers with, a list unless `kind` says.

    Raises:
        Failed: sonarr answered with an error status, sent no answer, or answered with
            JSON of another type than `kind`.
    """
    request = Request(
        f"{base_url}/api/v3/{path}",
        headers={"X-Api-Key": api_key, "Accept": "application/json"},
    )
    try:
        with open_url(request, timeout=TIMEOUT) as response:
            body = response.read()
    except urllib.error.HTTPError as err:
        raise Failed(f"GET /api/v3/{path} answered HTTP {err.code}") from err
    except OSError as err:
        raise Failed(f"GET /api/v3/{path} got no answer: {err}") from err
    try:
        data = json.loads(body)
    except ValueError as err:
        raise Failed(f"GET /api/v3/{path} answered with no JSON") from err
    if not isinstance(data, kind):
        raise Failed(
            f"GET /api/v3/{path} answered with JSON that is not a {TYPE_NAMES[kind]}"
        )
    return data


def check_rootfolders(folders: list) -> str:
    """Prove every root folder resolves inside the pod, at a path under /data.

    `accessible` is sonarr's own answer to "can I stat this path right now", and `freeSpace`
    is read from the filesystem the mount leads to. sonarr stores absolute in-container paths,
    so a folder outside /data means the pod does not present the media tree where the
    database expects it.
    """
    if not folders:
        raise Failed("sonarr reports no root folder")
    broken = [
        f.get("path")
        for f in folders
        if not f.get("accessible")
        or not str(f.get("path", "")).startswith("/data/")
        or "freeSpace" not in f
    ]
    if broken:
        raise Failed(f"root folders that do not resolve in the pod: {broken}")
    free = folders[0]["freeSpace"] / GIB
    paths = ", ".join(f["path"] for f in folders)
    return f"root folders resolve inside the pod: {paths} (free space {free:.0f} GiB)"


def check_series(series: list) -> str:
    """Prove every series sits under /data and some episode files are measured on disk.

    A non-zero `sizeOnDisk` is read through the mount, so the pod is reading real files and
    not an empty tree that happens to exist. An empty library fails the second half.
    """
    outside = [
        s.get("path") for s in series if not str(s.get("path", "")).startswith("/data/")
    ]
    if outside:
        raise Failed(
            f"{len(series)} series, but these paths sit outside /data: {outside}"
        )
    sizes = [(s.get("statistics") or {}).get("sizeOnDisk") or 0 for s in series]
    if not any(sizes):
        raise Failed(f"{len(series)} series, and none has an episode file on disk")
    return (
        f"{len(series)} series, every path under /data, and {sum(sizes) / GIB:.1f} GiB of "
        "episode files measured through the mount"
    )


# The non-null fields janitorr parses from each sonarr answer, with the JSON type each must
# hold. A missing string or list fails janitorr's read; a missing number or boolean can read
# as 0 or false, which misjudges silently.
SERIES_FIELDS = {
    "cleanTitle": str,
    "id": int,
    "monitored": bool,
    "path": str,
    "qualityProfileId": int,
    "rootFolderPath": str,
    "seasonFolder": bool,
    "seasons": list,
    "seriesType": str,
    "tags": list,
    "title": str,
    "titleSlug": str,
    "tvMazeId": int,
    "tvRageId": int,
    "tvdbId": int,
    "year": int,
}
SEASON_FIELDS = {"monitored": bool, "seasonNumber": int}
TAG_FIELDS = {"id": int, "label": str}
QUALITY_PROFILE_FIELDS = {"id": int, "name": str, "upgradeAllowed": bool, "items": list}
HISTORY_FIELDS = {
    "data": dict,
    "date": str,
    "eventType": str,
    "id": int,
    "quality": dict,
    "seriesId": int,
    "episodeId": int,
}
EPISODE_FIELDS = {
    "id": int,
    "seriesId": int,
    "seasonNumber": int,
    "episodeNumber": int,
    "hasFile": bool,
}
# janitorr parses this answer as an episode and uses only its `path`.
EPISODE_FILE_FIELDS = {"id": int, "seriesId": int, "seasonNumber": int, "path": str}
# The one history event janitorr ages a season by; a season without one is never deleted.
IMPORT_EVENT = "downloadFolderImported"
# Sonarr's `EpisodeHistoryEventType` names. A name outside them means sonarr renamed an event,
# and a renamed import event would leave janitorr selecting nothing.
EVENT_TYPES = frozenset(
    {
        "unknown",
        "grabbed",
        "seriesFolderImported",
        IMPORT_EVENT,
        "downloadFailed",
        "episodeFileDeleted",
        "episodeFileRenamed",
        "downloadIgnored",
    }
)


def misfits(what: str, records: list, fields: Mapping[str, type]) -> list[str]:
    """Name each field of `fields` that a record lacks or holds as another JSON type.

    `bool` subclasses `int` in Python, so the type is compared exactly.
    """
    found = []
    for n, record in enumerate(records):
        if not isinstance(record, dict):
            found.append(f"{what}[{n}] is not a JSON object")
            continue
        found += [
            f"{what}[{n}].{name} is "
            f"{TYPE_NAMES[type(record[name])] if name in record else 'missing'}, "
            f"not {TYPE_NAMES[kind]}"
            for name, kind in fields.items()
            if name not in record or type(record[name]) is not kind
        ]
    return found


def require(found: list[str]) -> None:
    """Fail naming the first misfit fields, as janitorr would fail its read.

    Raises:
        Failed: `found` is not empty.
    """
    if found:
        raise Failed(
            "sonarr no longer answers as janitorr reads it, so janitorr's next deletion "
            f"pass would fail or misjudge: {found[:10]}"
        )


def first_import(
    base_url: str, api_key: str, series: list
) -> tuple[dict, int, dict] | None:
    """Find the first season with files whose history holds an import janitorr ages by.

    Each season's history is read through the query janitorr sends, in sonarr's order, and
    the walk stops at the first hit. A library with no such import is library state, not a
    changed API: janitorr then deletes nothing, so it returns None rather than failing. An
    event type outside `EVENT_TYPES` matters only then, as a sign the import event was renamed.

    Returns:
        The series, the season number and the import record, or None when no season holds one.

    Raises:
        Failed: No season holds an import, and the history read names an event type outside
            `EVENT_TYPES`.
    """
    unknown = set()
    for show in series:
        for season in show["seasons"]:
            if not (season.get("statistics") or {}).get("episodeFileCount"):
                continue
            number = season["seasonNumber"]
            path = f"history/series?seriesId={show['id']}&seasonNumber={number}"
            history = read(base_url, api_key, path)
            require(misfits("history", history, {"eventType": str}))
            unknown |= {r["eventType"] for r in history} - EVENT_TYPES
            for record in history:
                data = record.get("data")
                if (
                    record["eventType"] == IMPORT_EVENT
                    and isinstance(data, dict)
                    and data.get("droppedPath")
                    and data.get("importedPath")
                ):
                    return show, number, record
    if unknown:
        raise Failed(
            f"no season holds a `{IMPORT_EVENT}` import, and history names event types "
            f"{sorted(unknown)} that sonarr did not have: the import event may be renamed, "
            "and janitorr would select nothing"
        )
    return None


def check_janitorr(base_url: str, api_key: str, series: list) -> str:
    """Prove sonarr still answers each read janitorr's deletion pass makes, as janitorr reads it.

    janitorr deletes live, and upstream supports Sonarr v5 only once it ships stable, so each
    sonarr bump re-proves janitorr's reads before its next pass. The writes janitorr sends,
    `PUT /series/{id}` and the deletes, are not exercised.

    Raises:
        Failed: A read answers with a missing or retyped field, an unknown history event
            type, or a date janitorr cannot parse. A library with nothing for janitorr to
            select passes, and the report line says which reads went unchecked.
    """
    require(misfits("series", series, SERIES_FIELDS))
    require(
        [
            m
            for show in series
            for m in misfits(
                f"series {show['id']} seasons", show["seasons"], SEASON_FIELDS
            )
        ]
        + misfits("tag", read(base_url, api_key, "tag"), TAG_FIELDS)
        + misfits(
            "qualityprofile",
            read(base_url, api_key, "qualityprofile"),
            QUALITY_PROFILE_FIELDS,
        )
    )
    checked = f"janitorr's reads answer as it parses them: {len(series)} series, the tags, the quality profiles"
    found = first_import(base_url, api_key, series)
    if found is None:
        return (
            f"{checked}; no season with files holds a `{IMPORT_EVENT}` import, so janitorr "
            "selects nothing and its history, episode and file reads go unchecked"
        )
    show, season, record = found
    require(misfits("history", [record], HISTORY_FIELDS))
    date = record["date"]
    try:
        local = date.endswith("Z") and datetime.fromisoformat(date[:-1]).tzinfo is None
    except ValueError:
        local = False
    if not local:
        raise Failed(
            f"history date {date!r} is not an ISO time ending in Z, and janitorr parses "
            "it as a local time after dropping the last character"
        )
    path = f"episode?seriesId={show['id']}&seasonNumber={season}"
    episodes = read(base_url, api_key, path)
    require(misfits("episode", episodes, EPISODE_FIELDS))
    with_files = [e for e in episodes if e["hasFile"]]
    if not with_files:
        return (
            f"{checked}, and series {show['id']} season {season}'s import and episodes"
        )
    require(misfits("episode with a file", with_files, {"episodeFileId": int}))
    file_id = with_files[0]["episodeFileId"]
    episode_file = read(base_url, api_key, f"episodefile/{file_id}", dict)
    require(misfits("episodefile", [episode_file], EPISODE_FILE_FIELDS))
    return f"{checked}, and series {show['id']} season {season}'s import, episodes and file"


def run(env: Mapping[str, str]) -> list[str]:
    """Run the three checks, and return one report line each.

    Raises:
        Failed: The first check that failed.
    """
    base_url, api_key = env["SONARR_URL"].rstrip("/"), env["SONARR_API_KEY"]
    folders = read(base_url, api_key, "rootfolder")
    series = read(base_url, api_key, "series")
    return [
        f"verifying sonarr's Deployment {env.get('SONARR_DEPLOYMENT_DIGEST8', 'unknown')}",
        check_rootfolders(folders),
        check_series(series),
        check_janitorr(base_url, api_key, series),
    ]


if __name__ == "__main__":
    sys.exit(main("sonarr-verify", __doc__, run))
