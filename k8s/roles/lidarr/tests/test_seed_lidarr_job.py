"""The seed Job as Flux receives it, and its script run twice against a fixture Lidarr API.

Run: uv run pytest k8s/roles/lidarr/tests/test_seed_lidarr_job.py
"""

import copy
import json
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import seed_lidarr_quality_profiles as seed
from test_seed_lidarr_album_releases import (
    ALBUM_RELEASES,
    _album,
    _artist_path,
    _file,
    _track,
)
from test_seed_lidarr_quality_profiles import (
    OWNED,
    PROFILES,
    STANDARD,
    TERMS,
    _profile,
    _release,
    allowed_names,
)
from lib import yaml_fast
from lib.json_types import as_object
from renderer import shadow_diff
from renderer.renderer_lib import cluster
from renderer.renderer_lib.context import load_stubs
from renderer.tests._job_census import problems
from lib.tag_kinds import VERIFY

KEY = "fixture-key"


@pytest.fixture(scope="module")
def verify_docs(tmp_path_factory) -> list[dict]:
    path = tmp_path_factory.mktemp("stubs") / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(path)]) == 0
    rendered = cluster.render_tag("lidarr", load_stubs(path))
    return [
        as_object(doc, f"{name} manifest")
        for name, text in sorted(rendered.kinds[VERIFY].items())
        if name != "kustomization.yaml"
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]


def _jobs(docs: list[dict]) -> list[dict]:
    return [d for d in docs if d["kind"] == "Job"]


def _quality_job(docs: list[dict]) -> dict:
    (job,) = [
        j
        for j in _jobs(docs)
        if j["metadata"]["name"].startswith("lidarr-quality-profiles-seed-")
    ]
    return job


def test_lidarr_verify_passes_every_job_census_row(verify_docs) -> None:
    assert problems({"lidarr-verify": verify_docs}) == []
    assert len(_jobs(verify_docs)) == 2


def test_the_job_reads_the_key_lidarr_applies_and_the_declared_profiles(
    verify_docs,
) -> None:
    (container,) = _quality_job(verify_docs)["spec"]["template"]["spec"]["containers"]
    env = {e["name"]: e for e in container["env"]}
    assert env["LIDARR_API_KEY"]["valueFrom"]["secretKeyRef"] == {
        "name": "lidarr-exportarr",
        "key": "api_key",
    }
    assert json.loads(env["LIDARR_QUALITY_PROFILES"]["value"]) == PROFILES
    assert json.loads(env["LIDARR_RELEASE_IGNORED_TERMS"]["value"]) == TERMS
    assert json.loads(env["LIDARR_ALBUM_RELEASES"]["value"]) == ALBUM_RELEASES
    assert env["LIDARR_URL"]["value"] == "http://lidarr.homelab.svc.cluster.local:8686"


class _Lidarr:
    """A local server keeping quality and release profiles as Lidarr's `/api/v1` does.

    `writes` names each write as `<method> <collection>`. An album PUT queues a
    `RescanFolders` command, as Lidarr's release switch does. The first `GET command` answers
    it as started, then finishes it, and only then does Lidarr list `unmapped_by_switch` as
    unmapped.
    """

    def __init__(
        self,
        rows: list[dict],
        releases: list[dict],
        albums: list[dict] | None = None,
        unmapped_by_switch: list[dict] | None = None,
        tracks: dict[int, list[dict]] | None = None,
    ):
        self.tables = {
            "qualityprofile": copy.deepcopy(rows),
            "releaseprofile": copy.deepcopy(releases),
            "album": copy.deepcopy(albums or []),
        }
        # Manual-import rows of the files Lidarr lists unmapped, and each release's tracks.
        self.unmapped: list[dict] = []
        self.unmapped_by_switch = copy.deepcopy(unmapped_by_switch or [])
        self.commands: list[dict] = []
        self.tracks = copy.deepcopy(tracks or {})
        self.imports: list[dict] = []
        self.writes: list[str] = []
        state = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self, code, body):
                payload = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def _body(self):
                return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

            def _table(self):
                return self.path.removeprefix("/api/v1/").split("/")[0]

            def do_GET(self):
                bodies = {
                    "/api/v1/qualityprofile": state.tables["qualityprofile"],
                    "/api/v1/qualityprofile/schema": _profile(""),
                    "/api/v1/releaseprofile": state.tables["releaseprofile"],
                }
                album_query = "/api/v1/album?foreignAlbumId="
                if self.path.startswith(album_query):
                    wanted = self.path.removeprefix(album_query)
                    bodies[self.path] = [
                        a
                        for a in state.tables["album"]
                        if a["foreignAlbumId"] == wanted
                    ]
                url = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(url.query)
                if self.path == "/api/v1/trackfile?unmapped=true":
                    bodies[self.path] = [
                        {"albumId": 0, "path": r["path"]} for r in state.unmapped
                    ]
                elif url.path.startswith("/api/v1/artist/"):
                    artist_id = int(url.path.rsplit("/", 1)[1])
                    bodies[self.path] = {
                        "id": artist_id,
                        "path": _artist_path(artist_id),
                    }
                elif url.path == "/api/v1/manualimport":
                    folder = query["folder"][0] + "/"
                    bodies[self.path] = [
                        r for r in state.unmapped if r["path"].startswith(folder)
                    ]
                elif url.path == "/api/v1/track":
                    release_id = int(query["albumReleaseId"][0])
                    bodies[self.path] = state.tracks.get(release_id, [])
                elif self.path == "/api/v1/command":
                    bodies[self.path] = copy.deepcopy(state.commands)
                    for command in state.commands:
                        command["status"] = "completed"
                    if state.commands:
                        state.unmapped += state.unmapped_by_switch
                        state.unmapped_by_switch = []
                if self.headers.get("X-Api-Key") != KEY:
                    self._answer(401, {})
                elif self.path not in bodies:
                    self._answer(404, {})
                else:
                    self._answer(200, bodies[self.path])

            def do_POST(self):
                if self._table() == "command":
                    command = self._body()
                    state.imports.append(command)
                    state.writes.append("POST command")
                    for f in command["files"]:
                        state.unmapped = [
                            r for r in state.unmapped if r["path"] != f["path"]
                        ]
                        for t in state.tracks[f["albumReleaseId"]]:
                            t["hasFile"] = t["hasFile"] or t["id"] in f["trackIds"]
                    self._answer(201, {"id": 1, "name": command["name"]})
                    return
                rows = state.tables[self._table()]
                row = {**self._body(), "id": len(rows) + 10}
                rows.append(row)
                state.writes.append(f"POST {self._table()}")
                self._answer(201, row)

            def do_PUT(self):
                row = self._body()
                rows = state.tables[self._table()]
                rows[:] = [row if r["id"] == row["id"] else r for r in rows]
                state.writes.append(f"PUT {self._table()}")
                if self._table() == "album":
                    state.commands.append(
                        {"name": "RescanFolders", "status": "started"}
                    )
                self._answer(202, row)

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _run(job: dict, directory, lidarr: _Lidarr) -> subprocess.CompletedProcess:
    (container,) = job["spec"]["template"]["spec"]["containers"]
    env = {e["name"]: e["value"] for e in container["env"] if "value" in e}
    env |= {
        "LIDARR_URL": f"http://127.0.0.1:{lidarr.server.server_address[1]}",
        "LIDARR_API_KEY": KEY,
    }
    return subprocess.run(
        [
            sys.executable,
            "-E",
            "-s",
            str(directory / "seed_lidarr_quality_profiles.py"),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("start", ["shipped-profiles", "no-profiles"])
def test_a_second_run_changes_nothing(verify_docs, tmp_path, start) -> None:
    """`homelab/rerun-safe` names this test: the Job's second run writes nothing.

    From Lidarr's shipped `Standard` and `Lossless` and a seeded release profile whose terms
    were all rewritten since, the first run updates all three; from empty lists it creates
    them. `Any` and an unrelated release profile are on the server in the first case and must
    survive. The release switch unmaps two files in the first listed album's artist folder,
    which Lidarr lists only after its rescan: one for an empty track, which the first run
    imports pinned to the declared release, and one for a track that has a file, which stays
    unmapped.
    """
    job = _quality_job(verify_docs)
    (volume,) = job["spec"]["template"]["spec"]["volumes"]
    configmap = next(
        d
        for d in verify_docs
        if d["kind"] == "ConfigMap"
        and d["metadata"]["name"] == volume["configMap"]["name"]
    )
    for key, text in configmap["data"].items():
        (tmp_path / key).write_text(text)
    shipped = [_profile("Any", 1), _profile("Lossless", 2), _profile("Standard", 3)]
    releases = [
        _release(1, ["karaoke"]),
        _release(2, ["/an old regex/i", seed.OWNER_TERM], enabled=False),
    ]
    *in_library, removed = ALBUM_RELEASES
    albums = [_album(n, spec) for n, spec in enumerate(in_library)]
    first_album, *_ = albums
    folder = _artist_path(first_album["artistId"])
    unmapped = [
        _file(f"{folder}/01.flac", first_album["id"], "rec-1", "One"),
        _file(f"{folder}/02.flac", first_album["id"], "rec-2", "Two"),
    ]
    declared_release = first_album["id"] * 10 + 2
    tracks = {
        declared_release: [
            _track(201, "rec-1", "One"),
            _track(202, "rec-2", "Two", True),
        ]
    }
    if start == "shipped-profiles":
        lidarr = _Lidarr(shipped, releases, albums, unmapped, tracks)
    else:
        lidarr = _Lidarr([], [], albums, unmapped, tracks)
    imported = (
        f"lidarr: album {in_library[0]['title']!r} queued an import of 1 unmapped "
        "file(s) onto its declared release"
    )
    skipped = f"lidarr: album {removed['title']!r} is not in the library — skipped"
    try:
        first = _run(job, tmp_path, lidarr)
        assert first.returncode == 0, first.stderr
        verb = "updated" if start == "shipped-profiles" else "created"
        method = "PUT" if verb == "updated" else "POST"
        assert first.stdout.splitlines() == [
            f"lidarr: quality profile 'Standard' {verb}",
            f"lidarr: quality profile 'Lossless' {verb}",
            f"lidarr: release profile {verb}",
            *[
                f"lidarr: album {a['title']!r} now tracks its declared release"
                for a in in_library
            ],
            skipped,
            imported,
        ]
        assert lidarr.writes == [f"{method} qualityprofile"] * 2 + [
            f"{method} releaseprofile"
        ] + ["PUT album"] * len(in_library) + ["POST command"]
        second = _run(job, tmp_path, lidarr)
    finally:
        lidarr.close()
    assert second.returncode == 0, second.stderr
    assert second.stdout.splitlines() == [
        "lidarr: quality profile 'Standard' already declares this spec — no change",
        "lidarr: quality profile 'Lossless' already declares this spec — no change",
        "lidarr: release profile already declares this spec — no change",
        *[
            f"lidarr: album {a['title']!r} already tracks its declared release"
            for a in in_library
        ],
        skipped,
    ]
    assert len(lidarr.writes) == 4 + len(in_library)
    ((imported_file,),) = [command["files"] for command in lidarr.imports]
    assert imported_file | {"quality": None} == {
        "path": f"{folder}/01.flac",
        "artistId": first_album["artistId"],
        "albumId": first_album["id"],
        "albumReleaseId": declared_release,
        "trackIds": [201],
        "quality": None,
        "indexerFlags": 0,
        "disableReleaseSwitching": True,
    }
    assert [r["path"] for r in lidarr.unmapped] == [f"{folder}/02.flac"]
    by_name = {row["name"]: row for row in lidarr.tables["qualityprofile"]}
    assert allowed_names(by_name["Standard"]) == {*STANDARD["allowed"], "FLAC"}
    assert allowed_names(by_name["Lossless"]) == {"FLAC"}
    assert ("Any" in by_name) is (start == "shipped-profiles")
    ignoring = [
        r
        for r in lidarr.tables["releaseprofile"]
        if r["enabled"] and r["ignored"] == OWNED
    ]
    assert len(ignoring) == 1
    assert len(lidarr.tables["releaseprofile"]) == (
        2 if start == "shipped-profiles" else 1
    )
