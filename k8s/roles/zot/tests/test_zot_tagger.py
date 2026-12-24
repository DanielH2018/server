"""The keep-set tagger, driven through main() against fakes of the API server and of zot.

Run: uv run pytest k8s/roles/zot/tests/test_zot_tagger.py
"""

import json

import pytest
import zot_tagger

UPSTREAMS = {"ghcr.io": "ghcr", "lscr.io": "lscr", "docker.io": "dockerhub"}
INDEX = "application/vnd.oci.image.index.v1+json"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"


def digest(n: int) -> str:
    return f"sha256:{n:064x}"


def keep(n: int) -> str:
    return f"keep-{n:064x}"


def oci_repository(name, revision):
    status = {"artifact": {"revision": revision}} if revision else {}
    return {"metadata": {"name": name}, "status": status}


def kustomization(revision, source="homelab", suspended_by=None):
    suspend = {"suspend": True} if suspended_by else {}
    managed = [
        {
            "manager": "kustomize-controller",
            "operation": "Apply",
            "fieldsV1": {"f:spec": {"f:sourceRef": {}}},
        }
    ]
    if suspended_by:
        managed.append(
            {
                "manager": suspended_by,
                "operation": "Apply",
                "fieldsV1": {"f:spec": {"f:suspend": {}}},
            }
        )
    return {
        "metadata": {"managedFields": managed},
        "spec": {"sourceRef": {"name": source}, **suspend},
        "status": {"lastAppliedRevision": revision} if revision else {},
    }


SETTLED = (
    [
        oci_repository("homelab", f"prod@{digest(1)}"),
        oci_repository("last-good", f"last-good@{digest(1)}"),
    ],
    [kustomization(f"prod@{digest(1)}")],
)


class FakeKube(zot_tagger.Http):
    """Serves `pods` as the pod list and `others` as every other workload list.

    `flux` is the OCIRepository list and the Kustomization list.
    """

    def __init__(self, pods=(), others=(), status=200, flux=SETTLED):
        super().__init__("https://api", {}, 1)
        self.others = list(others)
        repositories, kustomizations = flux
        self.lists = {
            "/api/v1/pods": list(pods),
            zot_tagger.OCI_REPOSITORIES: repositories,
            zot_tagger.KUSTOMIZATIONS: kustomizations,
        }
        self.status = status
        self.calls = []

    def call(self, method, path, body=None, headers=None, timeout=None):
        self.calls.append(path)
        items = self.lists.get(path, self.others)
        return self.status, {}, json.dumps({"items": items}).encode()


class FakeZot(zot_tagger.Http):
    """zot as manifests by digest, tags per repository, and a record of every call.

    `upstream` holds what a GET of a missing digest or a tag syncs in; `broken` names the
    repositories whose every manifest GET answers 503. Every call times out until `down`
    calls have, as at boot before zot is Ready; None keeps it down for good.
    """

    def __init__(self, upstream=None, broken=(), down: int | None = 0):
        super().__init__("http://zot", {}, 1)
        self.manifests = {}
        self.tag_map = {}
        self.upstream = upstream or {}
        self.broken = set(broken)
        self.down = down
        self.calls = []

    def hold(self, repo, dig, media_type=MANIFEST, body=None, tags=()):
        body = body if body is not None else json.dumps({"d": dig}).encode()
        self.manifests[(repo, dig)] = (media_type, body)
        for tag in tags:
            self.tag_map.setdefault(repo, {})[tag] = dig

    def call(self, method, path, body=None, headers=None, timeout=None):
        self.calls.append((method, path))
        if self.down is None or len(self.calls) <= self.down:
            raise zot_tagger.Failed(f"{method} {path} failed: timed out")
        if path == "/v2/":
            return 200, {}, b"{}"
        if path == "/v2/_catalog":
            repos = sorted({repo for repo, _ in self.manifests})
            return 200, {}, json.dumps({"repositories": repos}).encode()
        repo, _, rest = path.removeprefix("/v2/").rpartition("/manifests/")
        if not repo:
            repo = path.removeprefix("/v2/").removesuffix("/tags/list")
            if repo not in self.tag_map and not any(
                r == repo for r, _ in self.manifests
            ):
                return 404, {}, b""
            return (
                200,
                {},
                json.dumps({"tags": sorted(self.tag_map.get(repo, {}))}).encode(),
            )
        if method == "GET":
            if repo in self.broken:
                return 503, {}, b""
            ref = self.tag_map.get(repo, {}).get(rest, rest)
            if (repo, ref) not in self.manifests and (repo, rest) in self.upstream:
                ref, media_type, raw = self.upstream[(repo, rest)]
                self.hold(repo, ref, media_type, raw)
            if (repo, ref) not in self.manifests:
                return 404, {}, b""
            media_type, raw = self.manifests[(repo, ref)]
            return 200, {"Content-Type": media_type, "Docker-Content-Digest": ref}, raw
        if method == "PUT":
            held = [
                d
                for (r, d), (_, raw) in self.manifests.items()
                if r == repo and raw == body
            ]
            self.tag_map.setdefault(repo, {})[rest] = held[0]
            return 201, {"Docker-Content-Digest": held[0]}, b""
        self.tag_map.get(repo, {}).pop(rest, None)
        return 202, {}, b""

    def tags(self, repo):
        return sorted(self.tag_map.get(repo, {}))

    def puts(self):
        return [path for method, path in self.calls if method == "PUT"]

    def deletes(self):
        return [path for method, path in self.calls if method == "DELETE"]


def index(*children):
    return json.dumps(
        {
            "mediaType": INDEX,
            "manifests": [
                {"digest": child, "platform": {"os": "linux", "architecture": arch}}
                for child, arch in children
            ],
        }
    ).encode()


def deployment(*images):
    return {
        "spec": {"template": {"spec": {"containers": [{"image": i} for i in images]}}}
    }


def pod(image, image_id):
    return {
        "spec": {"containers": [{"image": image}]},
        "status": {"containerStatuses": [{"image": image, "imageID": image_id}]},
    }


class FakeClock:
    """A monotonic clock that only `sleep` moves."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def run(kube, zot, new_per_run=10):
    env = {
        "ZOT_UPSTREAMS": json.dumps(UPSTREAMS),
        "ZOT_PLATFORM": "linux/amd64",
        "ZOT_NEW_PER_RUN": str(new_per_run),
    }
    clock = FakeClock()
    return zot_tagger.main(
        [], env, kube, zot_tagger.Zot(zot, sleep=clock.sleep, clock=clock)
    )


@pytest.mark.parametrize(
    ("image", "expected"),
    [
        ("ghcr.io/danielh2018/nut:sha-1", ("ghcr/danielh2018/nut", "sha-1", None)),
        (
            f"lscr.io/linuxserver/bazarr:v1@{digest(1)}",
            ("lscr/linuxserver/bazarr", "v1", digest(1)),
        ),
        (
            f"docker.io/library/redis@{digest(2)}",
            ("dockerhub/library/redis", None, digest(2)),
        ),
        (
            "index.docker.io/grafana/grafana:12",
            ("dockerhub/grafana/grafana", "12", None),
        ),
        ("alpine", ("dockerhub/library/alpine", "latest", None)),
        ("quay.io/metallb/speaker:v0.16.2", None),
        (digest(3), None),
    ],
)
def test_a_ref_maps_to_its_upstreams_zot_path_and_another_registry_to_none(
    image, expected
):
    ref = zot_tagger.parse_ref(image, UPSTREAMS)
    assert (ref and (ref.repo, ref.tag, ref.digest)) == expected


def test_a_pinned_index_and_its_amd64_child_are_tagged_with_their_exact_bytes():
    repo = "dockerhub/library/redis"
    body = index((digest(11), "amd64"), (digest(12), "arm64"))
    zot = FakeZot(upstream={(repo, digest(10)): (digest(10), INDEX, body)})
    zot.hold(repo, digest(11))
    assert run(FakeKube(others=[deployment(f"redis:7@{digest(10)}")]), zot) == 0
    assert zot.tags(repo) == sorted([keep(10), keep(11)])
    assert zot.tag_map[repo][keep(10)] == digest(10)
    assert not any(digest(12) in path for _, path in zot.calls)


def test_a_tag_a_pod_runs_resolves_from_its_image_id_without_asking_zot_for_the_tag():
    repo = "ghcr/danielh2018/nut"
    zot = FakeZot()
    zot.hold(repo, digest(20))
    kube = FakeKube(
        pods=[
            pod(
                "ghcr.io/danielh2018/nut:sha-1", f"ghcr.io/danielh2018/nut@{digest(20)}"
            )
        ]
    )
    assert run(kube, zot) == 0
    assert zot.tags(repo) == [keep(20)]
    assert ("GET", f"/v2/{repo}/manifests/sha-1") not in zot.calls


def test_a_tag_with_no_pod_resolves_through_zot():
    repo = "ghcr/danielh2018/valheim"
    zot = FakeZot()
    zot.hold(repo, digest(30), tags=["sha-2"])
    assert (
        run(FakeKube(others=[deployment("ghcr.io/danielh2018/valheim:sha-2")]), zot)
        == 0
    )
    assert keep(30) in zot.tags(repo)


def test_a_second_run_pushes_nothing():
    repo = "lscr/linuxserver/bazarr"
    zot = FakeZot()
    zot.hold(repo, digest(40))
    kube = FakeKube(others=[deployment(f"lscr.io/linuxserver/bazarr@{digest(40)}")])
    assert run(kube, zot) == 0
    zot.calls.clear()
    assert run(kube, zot) == 0
    assert zot.puts() == []


def test_the_sweep_untags_only_a_stale_keep_tag_under_an_upstream_prefix():
    repo = "dockerhub/library/nginx"
    body = index((digest(51), "amd64"))
    zot = FakeZot()
    zot.hold(repo, digest(50), INDEX, body, tags=[keep(50)])
    zot.hold(repo, digest(51), tags=[keep(51)])
    zot.hold(repo, digest(52), tags=[keep(52), "1.29"])
    zot.hold("homelab-manifests", digest(53), tags=[keep(53)])
    assert run(FakeKube(others=[deployment(f"nginx@{digest(50)}")]), zot) == 0
    assert zot.tags(repo) == sorted(["1.29", keep(50), keep(51)])
    assert zot.tags("homelab-manifests") == [keep(53)]


OLD, NEW = f"prod@{digest(1)}", f"prod@{digest(2)}"
LAST_GOOD = oci_repository("last-good", f"last-good@{digest(1)}")


@pytest.mark.parametrize(
    "flux",
    [
        pytest.param(
            ([oci_repository("homelab", NEW), LAST_GOOD], [kustomization(NEW)]),
            id="a promotion is applied and not yet verified, or it failed",
        ),
        pytest.param(
            (
                [oci_repository("homelab", OLD), LAST_GOOD],
                [kustomization(OLD), kustomization(NEW)],
            ),
            id="a reset to last-good is fetched and one Kustomization has not applied it",
        ),
        pytest.param(
            (
                [oci_repository("homelab", OLD), LAST_GOOD],
                [
                    kustomization(OLD),
                    kustomization(NEW, suspended_by="homelab-operator"),
                ],
            ),
            id="a hand suspend holds a failed release after the reset",
        ),
        pytest.param(
            ([oci_repository("homelab", OLD)], [kustomization(OLD)]),
            id="last-good does not exist",
        ),
        pytest.param(
            (
                [oci_repository("homelab", None), oci_repository("last-good", None)],
                [kustomization(None)],
            ),
            id="no source has an artifact",
        ),
    ],
)
def test_an_image_only_last_good_names_stays_held_until_the_cluster_is_on_it(
    flux, capsys
):
    # fact: k8s/roles/zot/CLAUDE.md#What the tagger writes (the autonomous-role contract)
    repo = "ghcr/a/b"
    zot = FakeZot()
    zot.hold(repo, digest(110), tags=[keep(110)])
    zot.hold(repo, digest(111))
    kube = FakeKube(others=[deployment(f"ghcr.io/a/b@{digest(111)}")], flux=flux)
    assert run(kube, zot) == 0
    assert zot.tags(repo) == sorted([keep(110), keep(111)])
    assert "the sweep is skipped" in capsys.readouterr().out


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(
            kustomization(NEW, source="other"), id="it follows another source"
        ),
        pytest.param(
            kustomization(NEW, suspended_by="kustomize-controller"),
            id="flux_suspend holds it",
        ),
    ],
)
def test_a_kustomization_that_does_not_follow_releases_does_not_hold_the_sweep(other):
    repositories, kustomizations = SETTLED
    flux = (repositories, [*kustomizations, other])
    zot = FakeZot()
    zot.hold("ghcr/a/b", digest(120), tags=[keep(120)])
    zot.hold("ghcr/a/b", digest(121))
    kube = FakeKube(others=[deployment(f"ghcr.io/a/b@{digest(121)}")], flux=flux)
    assert run(kube, zot) == 0
    assert zot.tags("ghcr/a/b") == [keep(121)]


def test_a_repository_a_ref_failed_in_is_not_swept_and_the_run_fails(capsys):
    zot = FakeZot(broken={"ghcr/a/b"})
    zot.hold("ghcr/a/b", digest(60), tags=[keep(61)])
    assert run(FakeKube(others=[deployment(f"ghcr.io/a/b@{digest(60)}")]), zot) == 1
    assert zot.deletes() == []
    assert "failed: GET ghcr/a/b" in capsys.readouterr().out


def test_unreadable_workloads_fail_the_run_and_untag_nothing():
    zot = FakeZot()
    zot.hold("ghcr/a/b", digest(70), tags=[keep(70)])
    assert run(FakeKube(status=403), zot) == 1
    assert zot.calls == [("GET", "/v2/")]


def test_no_upstream_ref_skips_the_sweep_and_fails_the_run():
    zot = FakeZot()
    zot.hold("ghcr/a/b", digest(80), tags=[keep(80)])
    assert run(FakeKube(others=[deployment("quay.io/x/y:1")]), zot) == 1
    assert zot.deletes() == []


def test_refs_past_an_upstreams_cap_wait_and_their_repository_is_not_swept(capsys):
    zot = FakeZot()
    for n in (90, 91, 92):
        zot.hold("dockerhub/library/x", digest(n))
    zot.hold("dockerhub/library/x", digest(93), tags=[keep(93)])
    zot.hold("ghcr/a/b", digest(94))
    images = [f"x@{digest(n)}" for n in (90, 91, 92, 93)] + [
        f"ghcr.io/a/b@{digest(94)}"
    ]
    assert run(FakeKube(others=[deployment(*images)]), zot, new_per_run=1) == 0
    assert zot.tags("dockerhub/library/x") == sorted([keep(90), keep(93)])
    assert zot.tags("ghcr/a/b") == [keep(94)]
    assert "2 deferred to a later run" in capsys.readouterr().out


def test_a_run_waits_for_zots_v2_to_answer_before_it_tags():
    repo = "lscr/linuxserver/bazarr"
    zot = FakeZot(down=3)
    zot.hold(repo, digest(100))
    kube = FakeKube(others=[deployment(f"lscr.io/linuxserver/bazarr@{digest(100)}")])
    assert run(kube, zot) == 0
    assert zot.calls[:4] == [("GET", "/v2/")] * 4
    assert zot.tags(repo) == [keep(100)]


def test_a_zot_whose_v2_never_answers_fails_the_run_before_the_cluster_is_read(capsys):
    zot = FakeZot(down=None)
    kube = FakeKube(others=[deployment(f"lscr.io/linuxserver/bazarr@{digest(101)}")])
    assert run(kube, zot) == 1
    assert kube.calls == []
    assert set(zot.calls) == {("GET", "/v2/")}
    assert "failed: zot did not answer GET /v2/" in capsys.readouterr().out


def test_the_tagger_sends_the_writers_credential_as_basic_auth():
    header = zot_tagger.basic_auth({"ZOT_USER": "w", "ZOT_PASSWORD": "p:q"})
    assert header == {"Authorization": "Basic dzpwOnE="}
