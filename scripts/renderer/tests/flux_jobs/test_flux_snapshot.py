"""The snapshot Job snapshots each claim before its tag applies, and fails rather than guess.

The API server is a real localhost HTTP server over a fixture world, so every call goes
through `flux_job_connect.open_url` and the script reads real HTTP statuses. The clock and the
sleep are the test's own, so the readiness timeout costs nothing. ADR-0020 records the snapshot Job.

Run: uv run pytest scripts/renderer/tests/flux_jobs/test_flux_snapshot.py
"""

import http.server
import json
import threading
from datetime import datetime, timezone

import pytest

import flux_snapshot
from backup import volume_revert
from renderer.renderer_lib.snapshot import rbac
from flux_job_kube import Kube
from flux_snapshot import Claim, Config, Failed

TAG = "sonarr"
DIGEST8 = "0a1b2c3d"
TOKEN = "20261016120000"
# The app image being deployed, and the one before the app's last update.
IMAGE, OLDER = "sonarr:5@sha256:bb", "sonarr:4@sha256:aa"
LONGHORN = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system"
KUSTOMIZATION = (
    f"/apis/kustomize.toolkit.fluxcd.io/v1/namespaces/flux-system/kustomizations/{TAG}"
)

# An answer whose body stops short of its Content-Length.
CUT_OFF = -1


def _pvc_id(name: str) -> str:
    return f"media_{name}__PersistentVolumeClaim"


class World:
    """The objects the fake API server serves, and every call it received."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.kustomization: dict | None = {"status": {"inventory": {"entries": []}}}
        self.kustomization_status = 200
        self.pvcs: dict[str, str] = {}
        self.caps: dict[str, str] = {}
        self.snapshots: dict[str, dict] = {}
        self.becomes_ready = True
        self.snapshot_read_status = 200
        self.patch_status = 200
        self.listing_hides: set[str] = set()
        # The answers the next snapshot listings get in place of the list.
        self.listing_fails: list[int] = []
        self.base = ""

    def claim(self, name: str, listed: bool = True) -> None:
        """A bound PVC `name` in `media` on the volume `pvc-<name>`, in the inventory."""
        self.pvcs[name] = f"pvc-{name}"
        if listed:
            self.inventory(name)

    def inventory(self, *names: str) -> None:
        assert self.kustomization is not None
        self.kustomization["status"]["inventory"]["entries"] += [
            {"id": _pvc_id(n), "v": "v1"} for n in names
        ]

    def snapshot(
        self, name: str, volume: str, created: str, removed=False, size=0, image=""
    ):
        annotations = {flux_snapshot.IMAGE_ANNOTATION: image} if image else {}
        self.snapshots[name] = {
            "metadata": {
                "name": name,
                "creationTimestamp": created,
                "annotations": annotations,
            },
            "spec": {"volume": volume},
            "status": {"readyToUse": not removed, "markRemoved": removed, "size": size},
        }

    def methods(self, method: str) -> list[str]:
        return [path for m, path in self.calls if m == method]

    def answer(self, method: str, path: str, body: dict | None) -> tuple[int, dict]:
        self.calls.append((method, path))
        if path == KUSTOMIZATION:
            if self.kustomization is None:
                return 404, {}
            return self.kustomization_status, self.kustomization
        if path.startswith("/api/v1/namespaces/media/persistentvolumeclaims/"):
            name = path.rsplit("/", 1)[1]
            if name not in self.pvcs:
                return 404, {}
            return 200, {"spec": {"volumeName": self.pvcs[name]}}
        if path.startswith("/api/v1/persistentvolumes/"):
            name = path.rsplit("/", 1)[1]
            return 200, {
                "spec": {"csi": {"driver": "driver.longhorn.io", "volumeHandle": name}}
            }
        if path.startswith(f"{LONGHORN}/volumes/"):
            name = path.rsplit("/", 1)[1]
            spec = {"snapshotMaxSize": self.caps[name]} if name in self.caps else {}
            return 200, {"spec": spec, "status": {"state": "attached"}}
        if path == f"{LONGHORN}/snapshots" and method == "GET":
            if self.listing_fails:
                return self.listing_fails.pop(0), {"message": "unavailable"}
            items = [
                s for n, s in self.snapshots.items() if n not in self.listing_hides
            ]
            return 200, {"items": items}
        if path == f"{LONGHORN}/snapshots" and method == "POST":
            assert body is not None
            name = body["metadata"]["name"]
            if name in self.snapshots:
                return 409, {"message": "already exists"}
            self.snapshot(name, body["spec"]["volume"], "2026-10-16T12:00:00Z")
            self.snapshots[name]["metadata"]["annotations"] = body["metadata"].get(
                "annotations", {}
            )
            self.snapshots[name]["status"]["readyToUse"] = self.becomes_ready
            return 201, self.snapshots[name]
        if path.startswith(f"{LONGHORN}/snapshots/"):
            name = path.rsplit("/", 1)[1]
            if name not in self.snapshots:
                return 404, {}
            if method == "GET" and self.snapshot_read_status != 200:
                return self.snapshot_read_status, {"message": "forbidden"}
            if method == "PATCH":
                if self.patch_status != 200:
                    return self.patch_status, {"message": "refused"}
                assert body is not None
                found = self.snapshots[name]["metadata"]["annotations"]
                found.update(body["metadata"]["annotations"])
            if method == "DELETE":
                self.snapshots[name]["status"]["markRemoved"] = True
            return 200, self.snapshots[name]
        return 500, {"message": f"the fixture serves no {method} {path}"}


@pytest.fixture
def world():
    world = World()

    class Handler(http.server.BaseHTTPRequestHandler):
        def _serve(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            status, answer = world.answer(self.command, self.path, body)
            raw = json.dumps(answer).encode()
            missing = 1 if status == CUT_OFF else 0
            self.send_response(200 if missing else status)
            self.send_header("Content-Length", str(len(raw) + missing))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = do_PATCH = do_DELETE = _serve

        def log_message(self, format, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    ).start()
    world.base = f"http://127.0.0.1:{server.server_address[1]}"
    yield world
    server.shutdown()
    server.server_close()


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _run(world: World, *claims: str, retain: int = 3) -> list[str]:
    """Run the Job over `claims` in `media`; return what it logged."""
    cfg = Config(
        TAG, DIGEST8, tuple(Claim(c, "media", IMAGE) for c in claims), retain, 120, 2
    )
    clock, logged = Clock(), []
    flux_snapshot.run(
        Kube(world.base, "token"),
        cfg,
        now=lambda: datetime(2026, 10, 16, 12, 0, 0, tzinfo=timezone.utc),
        sleep=clock.sleep,
        clock=clock,
        log=logged.append,
    )
    return logged


def _name(claim: str) -> str:
    return flux_snapshot.snapshot_name(TAG, DIGEST8, claim, TOKEN)


def _old(
    world: World, claim: str, *stamps: str, removed: str = "", image: str = ""
) -> list[str]:
    """Earlier runs' snapshots of `claim`, one per creation time; the `removed` one markRemoved."""
    names = []
    for stamp in stamps:
        name = f"autodeploy-{TAG}-ffffffff-config-{stamp.replace('-', '')}"
        world.snapshot(
            name,
            f"pvc-{claim}",
            f"{stamp}T00:00:00Z",
            removed=stamp == removed,
            image=image,
        )
        names.append(name)
    return names


def test_a_claim_is_snapshotted_named_from_the_tag_digest_and_token(world):
    world.claim("sonarr-config")
    _run(world, "sonarr-config")
    assert _name("sonarr-config") == f"autodeploy-sonarr-{DIGEST8}-config-{TOKEN}"
    assert (
        world.snapshots[_name("sonarr-config")]["spec"]["volume"] == "pvc-sonarr-config"
    )


def test_a_snapshot_that_never_reports_ready_fails_before_any_prune(world):
    world.claim("sonarr-config")
    world.becomes_ready = False
    with pytest.raises(Failed, match="did not report readyToUse within 120s"):
        _run(world, "sonarr-config")
    assert world.methods("DELETE") == []


def test_an_existing_snapshot_of_the_same_name_fails_and_is_not_adopted(world):
    world.claim("sonarr-config")
    world.snapshot(
        _name("sonarr-config"),
        "pvc-sonarr-config",
        "2026-10-16T11:00:00Z",
        removed=True,
    )
    with pytest.raises(
        Failed,
        match=f"Snapshot CR longhorn-system/{_name('sonarr-config')} already exists",
    ):
        _run(world, "sonarr-config")
    assert f"{LONGHORN}/snapshots/{_name('sonarr-config')}" not in world.methods("GET")
    assert world.methods("DELETE") == []


def _recorded(world: World, name: str) -> str | None:
    """The app image the snapshot `name` records."""
    annotations = world.snapshots[name]["metadata"]["annotations"]
    return annotations.get(flux_snapshot.IMAGE_ANNOTATION)


def test_a_config_only_revision_leaves_the_copy_from_before_the_last_update(world):
    # fact: k8s/roles/volume-snapshot/CLAUDE.md#One copy is from before the app's last update
    world.claim("sonarr-config")
    [earlier] = _old(world, "sonarr-config", "2026-10-01", image=OLDER)
    before_update, middle, newest = _old(
        world, "sonarr-config", "2026-10-02", "2026-10-03", "2026-10-04", image=IMAGE
    )
    _run(world, "sonarr-config")
    assert world.methods("DELETE") == [
        f"{LONGHORN}/snapshots/{name}" for name in (earlier, middle)
    ]
    assert _recorded(world, _name("sonarr-config")) == IMAGE
    assert not world.snapshots[before_update]["status"]["markRemoved"]
    assert not world.snapshots[newest]["status"]["markRemoved"]


def test_the_revert_finds_this_revisions_copy_beside_the_spared_one(world):
    world.claim("sonarr-config")
    _old(world, "sonarr-config", "2026-10-01", "2026-10-02", "2026-10-03", image=IMAGE)
    _run(world, "sonarr-config")
    assert volume_revert.newest_snapshot(
        list(world.snapshots.values()),
        "pvc-sonarr-config",
        volume_revert.snapshot_prefix(TAG, DIGEST8, "sonarr-config"),
    ) == _name("sonarr-config")


def _same_version(world: World, claim: str) -> str:
    """A ready snapshot of `claim` from an earlier run at `DIGEST8`, newer than every `_old` one."""
    name = flux_snapshot.snapshot_name(TAG, DIGEST8, claim, "20261015000000")
    world.snapshot(name, f"pvc-{claim}", "2026-10-15T00:00:00Z")
    return name


def test_a_ready_snapshot_of_the_same_version_is_kept_and_nothing_is_pruned(world):
    # fact: k8s/roles/volume-snapshot/CLAUDE.md#A claim keeps its newest snapshot while the version is the same
    world.claim("sonarr-config")
    _old(world, "sonarr-config", "2026-10-01", "2026-10-02", "2026-10-03")
    kept = _same_version(world, "sonarr-config")
    logged = _run(world, "sonarr-config", retain=2)
    assert logged == [
        f"media/sonarr-config: kept {kept}, taken before this same version"
    ]
    assert world.methods("POST") == world.methods("DELETE") == []


def test_a_kept_snapshot_that_records_no_image_gets_this_revisions(world):
    # fact: k8s/roles/volume-snapshot/CLAUDE.md#One copy is from before the app's last update
    world.claim("sonarr-config")
    older = _old(world, "sonarr-config", "2026-10-01", "2026-10-02", "2026-10-03")
    kept = _same_version(world, "sonarr-config")
    _run(world, "sonarr-config")
    assert _recorded(world, kept) == IMAGE
    assert [_recorded(world, name) for name in older] == [None, None, None]
    assert world.methods("POST") == world.methods("DELETE") == []


@pytest.mark.parametrize("failure", [403, CUT_OFF])
def test_an_image_that_cannot_be_recorded_does_not_stop_the_deploy(world, failure):
    world.claim("sonarr-config")
    kept = _same_version(world, "sonarr-config")
    world.patch_status = failure
    logged = _run(world, "sonarr-config")
    assert logged[-1].startswith(f"{kept} does not record its app image: ")


def test_a_kept_snapshot_passes_a_volume_at_its_cap(world):
    # fact: k8s/roles/volume-snapshot/CLAUDE.md#A claim keeps its newest snapshot while the version is the same
    world.claim("sonarr-config")
    world.caps["pvc-sonarr-config"] = "100"
    world.snapshots[_same_version(world, "sonarr-config")]["status"]["size"] = 100
    _run(world, "sonarr-config")
    assert world.methods("POST") == []


def test_only_the_claim_without_a_snapshot_of_this_version_takes_one(world):
    world.claim("sonarr-config")
    world.claim("sonarr-logs")
    _same_version(world, "sonarr-config")
    _old(world, "sonarr-logs", "2026-10-01")
    _run(world, "sonarr-config", "sonarr-logs")
    assert _name("sonarr-config") not in world.snapshots
    assert _name("sonarr-logs") in world.snapshots


def test_a_newest_snapshot_that_is_not_ready_does_not_stand_in_for_a_new_one(world):
    # fact: k8s/roles/volume-snapshot/CLAUDE.md#A claim keeps its newest snapshot while the version is the same
    world.claim("sonarr-config")
    unready = _same_version(world, "sonarr-config")
    world.snapshots[unready]["status"]["readyToUse"] = False
    _run(world, "sonarr-config")
    assert _name("sonarr-config") in world.snapshots


@pytest.mark.parametrize("failure", [500, CUT_OFF])
def test_an_unreadable_list_takes_a_snapshot(world, failure):
    # fact: k8s/roles/volume-snapshot/CLAUDE.md#A claim keeps its newest snapshot while the version is the same
    world.claim("sonarr-config")
    _same_version(world, "sonarr-config")
    world.listing_fails = [failure]
    _run(world, "sonarr-config")
    assert _name("sonarr-config") in world.snapshots


def test_a_list_still_unreadable_at_the_prune_fails_and_deletes_nothing(world):
    world.claim("sonarr-config")
    world.listing_fails = [500, 500]
    with pytest.raises(Failed, match="nothing was deleted"):
        _run(world, "sonarr-config")
    assert _name("sonarr-config") in world.snapshots
    assert world.methods("DELETE") == []


def test_a_mark_removed_snapshot_does_not_count_toward_retention(world):
    # fact: k8s/roles/volume-snapshot/CLAUDE.md#Pruning is asynchronous, and a lingering CR is normal
    world.claim("sonarr-config")
    # Retain 3: this run's, the newest older live one and the oldest. The markRemoved CR sits
    # between the first two, so counting it would push one more live snapshot out of the window.
    _, second, *_ = _old(
        world,
        "sonarr-config",
        "2026-10-01",
        "2026-10-02",
        "2026-10-03",
        "2026-10-04",
        removed="2026-10-04",
    )
    _run(world, "sonarr-config", retain=3)
    assert world.methods("DELETE") == [f"{LONGHORN}/snapshots/{second}"]


def test_a_retain_below_three_still_keeps_three(world):
    world.claim("sonarr-config")
    _, middle, _ = _old(
        world, "sonarr-config", "2026-10-01", "2026-10-02", "2026-10-03"
    )
    _run(world, "sonarr-config", retain=0)
    assert world.methods("DELETE") == [f"{LONGHORN}/snapshots/{middle}"]


def test_a_reached_cap_fails_naming_the_cap_before_any_claim_is_snapshotted(world):
    # fact: k8s/roles/volume-snapshot/CLAUDE.md#What fails the Job
    world.claim("sonarr-config")
    world.claim("sonarr-logs")
    world.caps["pvc-sonarr-logs"] = "100"
    world.snapshot(
        "autodeploy-sonarr-ffffffff-logs-1",
        "pvc-sonarr-logs",
        "2026-10-01T00:00:00Z",
        size=100,
    )
    with pytest.raises(
        Failed, match=r"spec\.snapshotMaxSize of 100 bytes, 0 bytes of headroom"
    ):
        _run(world, "sonarr-config", "sonarr-logs")
    assert world.methods("POST") == []


@pytest.mark.parametrize("cap", ["", "0"])
def test_an_empty_or_zero_cap_reads_as_uncapped(world, cap):
    world.claim("sonarr-config")
    world.caps["pvc-sonarr-config"] = cap
    _old(world, "sonarr-config", "2026-10-01")
    world.snapshots[next(iter(world.snapshots))]["status"]["size"] = 10**12
    _run(world, "sonarr-config")
    assert world.snapshots[_name("sonarr-config")]["status"]["readyToUse"]


def test_a_listing_that_lacks_the_new_snapshot_fails_before_any_delete(world):
    world.claim("sonarr-config")
    _old(world, "sonarr-config", "2026-10-01", "2026-10-02", "2026-10-03")
    world.listing_hides.add(_name("sonarr-config"))
    with pytest.raises(Failed, match=f"lacks {_name('sonarr-config')}"):
        _run(world, "sonarr-config")
    assert world.methods("DELETE") == []


def test_a_new_claim_absent_live_and_from_the_inventory_is_skipped_and_logged(world):
    # fact: k8s/roles/volume-snapshot/CLAUDE.md#What fails the Job
    world.claim("sonarr-config")
    logged = _run(world, "sonarr-config", "sonarr-new")
    assert any(line.startswith("skip media/sonarr-new:") for line in logged)
    assert _name("sonarr-config") in world.snapshots
    assert _name("sonarr-new") not in world.snapshots


def test_a_claim_the_inventory_lists_and_the_cluster_lacks_fails_naming_the_pvc(world):
    # fact: k8s/roles/volume-snapshot/CLAUDE.md#What fails the Job
    world.claim("sonarr-config")
    world.inventory("sonarr-new")
    with pytest.raises(Failed, match="PVC media/sonarr-new is gone"):
        _run(world, "sonarr-config", "sonarr-new")
    assert world.methods("POST") == []


def test_a_tag_that_never_applied_skips_every_absent_claim(world):
    world.kustomization = None
    logged = _run(world, "sonarr-config")
    assert logged == [
        "skip media/sonarr-config: absent live and from the inventory, so it is new in this revision"
    ]


def test_a_refused_inventory_read_fails_rather_than_reading_as_new(world):
    world.kustomization_status = 403
    with pytest.raises(Failed, match="Kustomization sonarr answered HTTP 403"):
        _run(world, "sonarr-config")


def test_a_snapshot_name_over_63_bytes_fails_before_any_read_of_the_claim(world):
    with pytest.raises(Failed, match="over Longhorn's 63-byte delete limit"):
        _run(world, "sonarr-" + "x" * 30)
    assert world.methods("POST") == []


def test_the_script_answers_help_and_exits_zero(capsys):
    with pytest.raises(SystemExit) as exit_:
        flux_snapshot.main(["--help"])
    assert exit_.value.code == 0
    assert "Snapshot a flux-owned role's claims" in capsys.readouterr().out


def test_a_refused_snapshot_read_fails_at_once_naming_the_status(world):
    world.claim("sonarr-config")
    world.snapshot_read_status = 403
    with pytest.raises(
        Failed, match=f"Snapshot {_name('sonarr-config')} answered HTTP 403"
    ):
        _run(world, "sonarr-config")
    assert world.methods("DELETE") == []


_VERBS = {"POST": "create", "PATCH": "patch", "DELETE": "delete"}


def _request(method: str, path: str) -> tuple[str, str, str | None, str, str | None]:
    """A call as (verb, apiGroup, namespace, resource, name), the terms RBAC grants in."""
    parts = path.strip("/").split("/")
    group, rest = ("", parts[2:]) if parts[0] == "api" else (parts[1], parts[3:])
    namespace = None
    if rest[0] == "namespaces":
        namespace, rest = rest[1], rest[2:]
    resource, name = rest[0], rest[1] if len(rest) > 1 else None
    verb = _VERBS.get(method) or ("get" if name else "list")
    return verb, group, namespace, resource, name


def _uncovered(calls, docs) -> set[tuple]:
    """The calls in `calls` that no Role or ClusterRole in `docs` grants."""
    roles = [d for d in docs if d["kind"] in ("Role", "ClusterRole")]
    missing = set()
    for method, path in calls:
        verb, group, namespace, resource, name = _request(method, path)
        if not any(
            (
                role["kind"] == "ClusterRole"
                or role["metadata"]["namespace"] == namespace
            )
            and group in rule["apiGroups"]
            and resource in rule["resources"]
            and verb in rule["verbs"]
            and ("resourceNames" not in rule or name in rule["resourceNames"])
            for role in roles
            for rule in role["rules"]
        ):
            missing.add((verb, group, namespace, resource, name))
    return missing


_CLAIMS = ("sonarr-config", "sonarr-logs")


def _every_call(world: World) -> list[tuple[str, str]]:
    """A run that makes every kind of call the script has: read, cap list, create, prune, record."""
    world.claim("sonarr-config")
    world.claim("sonarr-logs")
    _same_version(world, "sonarr-logs")
    world.caps["pvc-sonarr-config"] = str(10**12)
    _old(world, "sonarr-config", "2026-10-01", "2026-10-02", "2026-10-03")
    _run(world, *_CLAIMS)
    assert {m for m, _ in world.calls} == {"GET", "POST", "PATCH", "DELETE"}
    return world.calls


def test_the_rendered_rbac_grants_every_call_the_script_makes(world):
    calls = _every_call(world)
    assert _uncovered(calls, rbac(TAG, _CLAIMS)) == set()


def test_rbac_without_the_snapshot_get_leaves_the_readiness_read_uncovered(world):
    calls = _every_call(world)
    docs = rbac(TAG, _CLAIMS)
    for role in docs:
        for rule in role.get("rules") or []:
            if rule["resources"] == ["snapshots"]:
                rule["verbs"].remove("get")
    assert _uncovered(calls, docs) == {
        ("get", "longhorn.io", "longhorn-system", "snapshots", _name("sonarr-config"))
    }
