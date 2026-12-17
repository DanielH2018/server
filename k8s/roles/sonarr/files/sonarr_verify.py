"""sonarr's verify Job: prove the library resolves inside sonarr's pod, read through its API.

`k8s/roles/sonarr/builder.py:verify` builds the Job, and the renderer emits it into `sonarr-verify`
(target slice D5, *A verify conversion lands as inert code*). It carries the same predicates as
the two Ansible asserts it replaced, "Fail if a root folder does not resolve inside the pod" and
"Fail if the cluster library is not intact", which sonarr's flip (D5.20) deleted with their API
reads. Sonarr answers both from its own
pod, so unlike tdarr's Job this one checks the live pod and not a copy of its wiring.

A third check, `check_maintainerr`, sends the reads Maintainerr sends sonarr and holds each
answer to the fields Maintainerr reads. Maintainerr acts on its collections through sonarr's V3
API while sonarr runs the v5 beta, and this Job runs on every sonarr bump, so a bump that breaks
those reads fails here before a collection acts. `SERIES_FIELDS` and its siblings copy the
fields Maintainerr 3.33.0's `SonarrSeries` and `SonarrEpisode` interfaces read; a Maintainerr
bump re-reads them. The check sends no write, so the writes stay a source read per sonarr bump.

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


# The fields Maintainerr's `SonarrSeries` and `SonarrEpisode` interfaces read from each sonarr
# answer, with the JSON type each must hold. A missing number or boolean can read as 0 or false,
# which misjudges a rule silently. `id` builds the paths Maintainerr sends next.
SERIES_FIELDS = {"id": int, "monitored": bool, "seasons": list, "tvdbId": int}
SEASON_FIELDS = {"monitored": bool, "seasonNumber": int}
EPISODE_FIELDS = {
    "id": int,
    "monitored": bool,
    "seasonNumber": int,
    "episodeFileId": int,
}
# Maintainerr deletes a file by its `id`, through `DELETE episodefile/{id}`.
EPISODE_FILE_FIELDS = {"id": int}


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
    """Fail naming the first misfit fields, as Maintainerr would misread the answer.

    Raises:
        Failed: `found` is not empty.
    """
    if found:
        raise Failed(
            "sonarr no longer answers as Maintainerr reads it, so Maintainerr's next rule "
            f"pass would fail or misjudge: {found[:10]}"
        )


def series_misfits(what: str, series: list) -> list[str]:
    """Name each series and season field Maintainerr reads that `series` lacks or retypes."""
    return misfits(what, series, SERIES_FIELDS) or [
        m
        for show in series
        for m in misfits(f"{what} {show['id']} seasons", show["seasons"], SEASON_FIELDS)
    ]


def check_maintainerr(base_url: str, api_key: str, series: list) -> str:
    """Prove sonarr still answers each read Maintainerr sends, with the fields it reads.

    Maintainerr acts on its collections through sonarr's V3 API, and sonarr runs the v5 beta,
    so each sonarr bump re-proves the reads before a collection acts. The per-series reads go
    to the first season with files. The writes Maintainerr sends, `PUT series/`,
    `PUT episode/{id}`, `PUT series/editor` and the deletes, are not sent: each sonarr bump
    re-reads them in source (`k8s/roles/maintainerr/CLAUDE.md`).

    Raises:
        Failed: A read answers with a missing or retyped field, or with JSON of another type.
            A library with no season holding a file passes, and the report line says which
            reads went unchecked.
    """
    require(series_misfits("series", series))
    checked = f"Maintainerr's reads answer as it reads them: {len(series)} series"
    found = next(
        (
            (show["id"], season["seasonNumber"])
            for show in series
            for season in show["seasons"]
            if (season.get("statistics") or {}).get("episodeFileCount")
        ),
        None,
    )
    if found is None:
        return (
            f"{checked}; no season holds a file, so the per-series reads go unchecked"
        )
    sid, season = found
    show = read(base_url, api_key, f"series/{sid}", dict)
    require(series_misfits("series/{id}", [show]))
    episodes = read(base_url, api_key, f"episode?seriesId={sid}&seasonNumber={season}")
    require(misfits("episode", episodes, EPISODE_FIELDS))
    files = read(base_url, api_key, f"episodefile?seriesId={sid}")
    require(misfits("episodefile", files, EPISODE_FILE_FIELDS))
    read(base_url, api_key, f"history/series?seriesId={sid}")
    if not episodes:
        return f"{checked}, and series {sid}'s series, files and history; its season {season} lists no episode"
    episode = read(base_url, api_key, f"episode/{episodes[0]['id']}", dict)
    require(misfits("episode/{id}", [episode], EPISODE_FIELDS))
    return (
        f"{checked}, and series {sid}'s series, season {season}'s episodes, an episode, "
        "files and history"
    )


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
        check_maintainerr(base_url, api_key, series),
    ]


if __name__ == "__main__":
    sys.exit(main("sonarr-verify", __doc__, run))
