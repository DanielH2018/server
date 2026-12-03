"""sonarr's verify Job: its script fails each broken library, and its render passes the census.

The render tests render the role's `templates/verify/` through `render_tag`, so the Job is
checked as Flux receives it in `sonarr-verify`. The script tests run the rendered ConfigMap's
two files, the script and its `flux_job_connect.py` copy, as the Job's container runs them,
against a local HTTP server that answers like sonarr's API. ADR-0020 records the decision.

Run: uv run pytest k8s/roles/sonarr/tests/test_sonarr_verify.py
"""

import json
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lib import yaml_fast
from lib.k8s_roles import K8S_ROLES
from renderer import shadow_diff
from renderer.renderer_lib import cluster
from renderer.renderer_lib.context import load_stubs
from renderer.tests._job_census import problems

TAG = "sonarr"
# A path into a role's tree, as any lookup names it; group 1 is the role.
ROLE_PATH = re.compile(r"\bk8s/roles/([^/'\"]+)/")
KEY = "fixture-key"
GOOD_FOLDERS = [{"path": "/data/media/tv", "accessible": True, "freeSpace": 2 * 2**40}]


def _show(sid: int, path: str, size: int, files: int) -> dict:
    """A series as sonarr's v3 API answers it, with every field janitorr parses."""
    return {
        **dict.fromkeys(("title", "cleanTitle", "titleSlug"), path.rsplit("/", 1)[-1]),
        **dict.fromkeys(("monitored", "seasonFolder"), True),
        **dict.fromkeys(
            ("id", "qualityProfileId", "tvMazeId", "tvRageId", "tvdbId"), sid
        ),
        "imdbId": None,
        "path": path,
        "rootFolderPath": "/data/media/tv",
        "seasons": [
            {
                "seasonNumber": 1,
                "monitored": True,
                "statistics": {"episodeFileCount": files},
            }
        ],
        "seriesType": "standard",
        "tags": [],
        "year": 2020,
        "statistics": {"sizeOnDisk": size},
    }


GOOD_SERIES = [
    _show(1, "/data/media/tv/Show", 5 * 2**30, 2),
    _show(2, "/data/media/tv/Other", 0, 0),
]
PATHS = {"droppedPath": "/data/torrents/a.mkv", "importedPath": "/data/media/tv/a.mkv"}
IDS = {"seriesId": 1, "seasonNumber": 1}
EVENT = {"id": 31, "episodeId": 5, "quality": {}, "data": PATHS, "seriesId": 1}
IMPORT = {
    **EVENT,
    "eventType": "downloadFolderImported",
    "date": "2026-11-01T12:00:00Z",
}
EPISODE = {"id": 5, **IDS, "episodeNumber": 1}
EPISODE_FILE = {"id": 7, **IDS, "path": "/data/media/tv/a.mkv"}
# janitorr's reads, keyed by the path and query it sends.
GOOD_API = {
    "/api/v3/tag": [{"id": 1, "label": "janitorr-keep"}],
    "/api/v3/qualityprofile": [
        {"id": 1, "name": "HD", "upgradeAllowed": True, "items": [{}]}
    ],
    "/api/v3/history/series?seriesId=1&seasonNumber=1": [
        {**IMPORT, "id": 30, "eventType": "grabbed", "data": {}},
        IMPORT,
    ],
    "/api/v3/episode?seriesId=1&seasonNumber=1": [
        {**EPISODE, "hasFile": True, "episodeFileId": 7},
        {**EPISODE, "id": 6, "episodeNumber": 2, "hasFile": False, "episodeFileId": 0},
    ],
    "/api/v3/episodefile/7": EPISODE_FILE,
}


@pytest.fixture(scope="module")
def stubs(tmp_path_factory):
    path = tmp_path_factory.mktemp("stubs") / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(path)]) == 0
    return load_stubs(path)


def _flip(stubs, overrides=None) -> list[dict]:
    """The `sonarr-verify` documents the role renders."""
    rendered = cluster.render_tag(TAG, {**stubs, **(overrides or {})})
    return [
        doc
        for name, text in sorted(rendered.verify.items())
        if name != "kustomization.yaml"
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]


@pytest.fixture(scope="module")
def flipped(stubs) -> list[dict]:
    return _flip(stubs)


def _job(docs: list[dict]) -> dict:
    """The verify Job; arr-notification's seed Job shares `sonarr-verify` with it."""
    (job,) = [
        doc
        for doc in docs
        if doc["kind"] == "Job"
        and doc["metadata"]["annotations"]["homelab/job-kind"] == "verify"
    ]
    return job


@pytest.fixture(scope="module")
def script_dir(flipped, tmp_path_factory):
    """The rendered ConfigMap's files, written out as the Job's volume mounts them."""
    directory = tmp_path_factory.mktemp("verify")
    configmap = next(
        doc
        for doc in flipped
        if doc["kind"] == "ConfigMap" and "sonarr_verify.py" in doc["data"]
    )
    for key, text in configmap["data"].items():
        (directory / key).write_text(text)
    return directory


def _serve(bodies, status=200):
    """A local server that answers each path in `bodies` as sonarr's API does."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("X-Api-Key") != KEY:
                code, body = 401, {"message": "Unauthorized"}
            elif self.path not in bodies:
                code, body = 404, {}
            else:
                code, body = status, bodies[self.path]
            payload = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _run(
    script_dir, folders=GOOD_FOLDERS, series=GOOD_SERIES, key=KEY, status=200, api=None
):
    bodies = {
        "/api/v3/rootfolder": folders,
        "/api/v3/series": series,
        **GOOD_API,
        **(api or {}),
    }
    server = _serve(bodies, status)
    try:
        env = {
            "SONARR_URL": f"http://127.0.0.1:{server.server_address[1]}",
            "SONARR_API_KEY": key,
            "SONARR_DEPLOYMENT_DIGEST8": "abcd1234",
        }
        return subprocess.run(
            [sys.executable, "-E", "-s", str(script_dir / "sonarr_verify.py")],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    finally:
        server.shutdown()
        server.server_close()


def test_an_intact_library_passes(script_dir):
    result = _run(script_dir)
    assert result.returncode == 0, result.stderr
    assert "root folders resolve inside the pod: /data/media/tv" in result.stdout
    assert "2 series, every path under /data, and 5.0 GiB" in result.stdout
    assert "janitorr's reads answer as it parses them: 2 series" in result.stdout
    assert "series 1 season 1's import, episodes and file" in result.stdout
    assert KEY not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("folders", "series", "message"),
    [
        ([], GOOD_SERIES, "sonarr reports no root folder"),
        (
            [{**GOOD_FOLDERS[0], "accessible": False}],
            GOOD_SERIES,
            "root folders that do not resolve in the pod: ['/data/media/tv']",
        ),
        (
            [{**GOOD_FOLDERS[0], "path": "/tv"}],
            GOOD_SERIES,
            "root folders that do not resolve in the pod: ['/tv']",
        ),
        (
            [{"path": "/data/media/tv", "accessible": True}],
            GOOD_SERIES,
            "root folders that do not resolve in the pod",
        ),
        (
            GOOD_FOLDERS,
            [*GOOD_SERIES, {"path": "/tv/Old", "statistics": {"sizeOnDisk": 1}}],
            "these paths sit outside /data: ['/tv/Old']",
        ),
        (
            GOOD_FOLDERS,
            [{**s, "statistics": {"sizeOnDisk": 0}} for s in GOOD_SERIES],
            "none has an episode file on disk",
        ),
        (GOOD_FOLDERS, [], "0 series, and none has an episode file on disk"),
    ],
    ids=[
        "no-root-folder",
        "inaccessible",
        "outside-data",
        "no-free-space",
        "series-outside-data",
        "empty-on-disk",
        "no-series",
    ],
)
def test_a_broken_library_fails_the_job(script_dir, folders, series, message):
    result = _run(script_dir, folders=folders, series=series)
    assert result.returncode == 1
    assert message in result.stderr


HISTORY = "/api/v3/history/series?seriesId=1&seasonNumber=1"
EPISODES = "/api/v3/episode?seriesId=1&seasonNumber=1"


@pytest.mark.parametrize(
    ("series", "api", "message"),
    [
        (
            [{k: v for k, v in GOOD_SERIES[0].items() if k != "tvMazeId"}],
            {},
            "series[0].tvMazeId is missing, not int",
        ),
        (
            [{**GOOD_SERIES[0], "seasonFolder": 1}],
            {},
            "series[0].seasonFolder is int, not bool",
        ),
        (
            GOOD_SERIES,
            {"/api/v3/tag": [{"id": 1, "name": "janitorr-keep"}]},
            "tag[0].label is missing, not str",
        ),
        (
            GOOD_SERIES,
            {HISTORY: [{**IMPORT, "eventType": "downloadImported"}]},
            "history names event types ['downloadImported'] that sonarr did not have",
        ),
        (
            GOOD_SERIES,
            {HISTORY: [{**IMPORT, "date": "2026-11-01T12:00:00+00:00"}]},
            "history date '2026-11-01T12:00:00+00:00' is not an ISO time ending in Z",
        ),
        (
            GOOD_SERIES,
            {HISTORY: [{k: v for k, v in IMPORT.items() if k != "episodeId"}]},
            "history[0].episodeId is missing, not int",
        ),
        (
            GOOD_SERIES,
            {EPISODES: [{**EPISODE, "hasFile": True, "episodeFileId": None}]},
            "episode with a file[0].episodeFileId is null, not int",
        ),
        (
            GOOD_SERIES,
            {"/api/v3/episodefile/7": {**EPISODE_FILE, "path": None}},
            "episodefile[0].path is null, not str",
        ),
        (
            GOOD_SERIES,
            {"/api/v3/episodefile/7": [EPISODE_FILE]},
            "GET /api/v3/episodefile/7 answered with JSON that is not a dict",
        ),
    ],
    ids=[
        "series-field-removed",
        "series-field-retyped",
        "tag-field-renamed",
        "import-event-renamed",
        "date-format-changed",
        "history-field-removed",
        "no-episode-file-id",
        "episodefile-field-removed",
        "episodefile-not-an-object",
    ],
)
def test_an_answer_janitorr_cannot_parse_fails_the_job(
    script_dir, series, api, message
):
    result = _run(script_dir, series=series, api=api)
    assert result.returncode == 1
    assert message in result.stderr


@pytest.mark.parametrize(
    ("api", "message"),
    [
        (
            {HISTORY: [{**IMPORT, "eventType": "seriesFolderImported"}]},
            "no season with files holds a `downloadFolderImported` import",
        ),
        (
            {EPISODES: [{**EPISODE, "hasFile": False, "episodeFileId": 0}]},
            "series 1 season 1's import and episodes",
        ),
        (
            {HISTORY: [{**IMPORT, "eventType": "episodeFileImported"}, IMPORT]},
            "series 1 season 1's import, episodes and file",
        ),
    ],
    ids=["library-imported-from-disk", "season-files-gone", "event-type-added"],
)
def test_library_state_janitorr_handles_passes(script_dir, api, message):
    result = _run(script_dir, api=api)
    assert result.returncode == 0, result.stderr
    assert message in result.stdout


def test_a_rejected_key_fails_the_job_without_printing_it(script_dir):
    result = _run(script_dir, key="wrong-key")
    assert result.returncode == 1
    assert "GET /api/v3/rootfolder answered HTTP 401" in result.stderr
    assert "wrong-key" not in result.stdout + result.stderr


def test_an_answer_that_is_not_a_list_fails_the_job(script_dir):
    result = _run(script_dir, folders={"message": "starting"})
    assert result.returncode == 1
    assert "answered with JSON that is not a list" in result.stderr


def test_the_flipped_job_passes_every_job_census_row(flipped):
    assert sorted(doc["kind"] for doc in flipped) == [
        "ConfigMap",
        "ConfigMap",
        "ConfigMap",
        "Job",
        "Job",
        "Job",
        "Secret",
        "ServiceAccount",
    ]
    assert problems({f"{TAG}-verify": flipped}) == []


def test_the_census_fails_the_flipped_job_once_its_spec_moves(flipped):
    """The red case for the name row: an edited spec under the rendered name is refused."""
    docs = [dict(doc) for doc in flipped]
    job = _job(docs)
    job["spec"] = {**job["spec"], "backoffLimit": 1}
    found = problems({f"{TAG}-verify": docs})
    assert any(line.startswith("name: ") for line in found)
    assert any(line.startswith("backoff: ") for line in found)


def test_the_census_fails_a_script_that_dials_without_the_helper(flipped):
    """The red case for the helper row: the script's own `urlopen` is refused."""
    docs = [dict(doc) for doc in flipped]
    index = next(
        i
        for i, doc in enumerate(docs)
        if doc["kind"] == "ConfigMap" and "sonarr_verify.py" in doc["data"]
    )
    data = dict(docs[index]["data"])
    data["sonarr_verify.py"] += "\nimport urllib.request\nurllib.request.urlopen('x')\n"
    docs[index] = {**docs[index], "data": data}
    found = problems({f"{TAG}-verify": docs})
    assert any("import urllib.request" in line for line in found)


def test_the_flipped_job_reads_sonarrs_service_with_sonarrs_key(flipped, stubs):
    pod = _job(flipped)["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    env = {e["name"]: e for e in container["env"]}
    assert env["SONARR_URL"]["value"] == "http://sonarr.homelab.svc.cluster.local:8989"
    assert env["SONARR_API_KEY"]["valueFrom"]["secretKeyRef"] == {
        "name": "sonarr-exportarr",
        "key": "api_key",
    }
    assert pod["automountServiceAccountToken"] is False
    assert _job(flipped)["spec"]["template"]["metadata"]["labels"] == {
        "app": "sonarr-verify"
    }
    flux = yaml_fast.safe_load((K8S_ROLES / "flux/defaults/main.yml").read_text())
    assert container["image"] == flux["flux_job_image"]


def _secret_refs(job: dict) -> set[tuple[str, str]]:
    """Each `(Secret name, key)` pair the Job's containers read by `secretKeyRef`."""
    pod = job["spec"]["template"]["spec"]
    return {
        (ref["name"], ref["key"])
        for container in pod["containers"]
        for env in container.get("env") or []
        if (ref := (env.get("valueFrom") or {}).get("secretKeyRef"))
    }


def _secret_keys(stubs) -> set[tuple[str, str]]:
    """Each `(Secret name, key)` pair sonarr's own render applies."""
    return {
        (doc["metadata"]["name"], key)
        for text in cluster.render_tag(TAG, stubs).files.values()
        for doc in yaml_fast.safe_load_all(text)
        if doc and doc.get("kind") == "Secret"
        for key in {**(doc.get("data") or {}), **(doc.get("stringData") or {})}
    }


def test_sonarrs_own_render_holds_the_secret_the_job_reads(flipped, stubs):
    """Every Secret key the Job reads is one sonarr's render applies, or its pod cannot start."""
    refs = _secret_refs(_job(flipped))
    assert refs, "the flipped Job reads no Secret, so this check reads nothing"
    assert refs - _secret_keys(stubs) == set()


def test_a_secret_sonarr_does_not_render_is_flagged(flipped, stubs):
    """The red case: a Job pointed at a Secret sonarr never applies fails the check above."""
    job = json.loads(json.dumps(_job(flipped)))
    (container,) = job["spec"]["template"]["spec"]["containers"]
    for env in container["env"]:
        if "valueFrom" in env:
            env["valueFrom"]["secretKeyRef"] = {"name": "sonarr-api", "key": "key"}
    assert _secret_refs(job) - _secret_keys(stubs) == {("sonarr-api", "key")}


def test_a_deployment_change_renames_the_job(stubs, tmp_path):
    """A new sonarr image changes the Deployment, so Flux runs the renamed Job again."""
    names = [
        _job(_flip(stubs, {"sonarr_k8s_image": image}))["metadata"]["name"]
        for n, image in enumerate(
            ("lscr.io/linuxserver/sonarr:4.0.20", "lscr.io/linuxserver/sonarr:4.0.21")
        )
    ]
    assert names[0] != names[1]


def test_the_staged_job_reads_no_other_roles_file():
    """The helper and the image come from `render_tag`, never a lookup into another role.

    A role's bundle re-renders, and Flux redeploys it, when a file it `lookup()`s in another
    role changes, and its
    scan reads `templates/verify/` too. tdarr's test has the same guard and its red case.
    `notification.yaml.j2` is arr-notification's seed Job, and its lookups into that role are
    deliberate: arr-notification's own test_seed_job.py pins them.
    """
    staged = sorted((K8S_ROLES / TAG / "templates" / "verify").glob("*.j2"))
    assert [p.name for p in staged] == [
        "job.yaml.j2",
        "notification.yaml.j2",
        "rbac.yaml.j2",
        "release-profile.yaml.j2",
    ]
    staged = [p for p in staged if p.name != "notification.yaml.j2"]
    assert [
        (path.name, role)
        for path in staged
        for role in ROLE_PATH.findall(path.read_text())
        if role != TAG
    ] == []
