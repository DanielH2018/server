"""The fresh-cluster case's files, archives and verdict (`fresh_cluster_drill.py`).

Run: uv run pytest scripts/deploy_tools/tests/release/test_fresh_cluster_drill.py
"""

import ipaddress
import json
import tarfile

import pytest
import yaml
from lib import yaml_fast
from lib.json_types import as_object
from deploy_tools import fresh_cluster_drill as fresh

DIGEST = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64
FAKE_KEY = "-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----\n"
URL = "oci://zot.homelab.svc.cluster.local:5006/homelab-manifests"


# --- The images -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ref", "name"),
    [
        (
            f"ghcr.io/fluxcd/source-controller:v1.9.6@{DIGEST}",
            f"ghcr.io/fluxcd/source-controller@{DIGEST}",
        ),
        (f"registry:3.1.2@{DIGEST}", f"docker.io/library/registry@{DIGEST}"),
        (f"grafana/alloy@{DIGEST}", f"docker.io/grafana/alloy@{DIGEST}"),
        (f"localhost:5000/app:1@{DIGEST}", f"localhost:5000/app@{DIGEST}"),
    ],
)
def test_containerd_name_drops_the_tag_and_normalizes_the_registry(ref, name):
    assert fresh.containerd_name(ref) == name


def test_containerd_name_refuses_a_reference_with_no_digest():
    with pytest.raises(ValueError, match="not pinned"):
        fresh.containerd_name("registry:3.1.2")


def test_the_kit_holds_the_three_controllers_and_zots_two_images_by_digest():
    images = fresh.kit_images()
    repos = {fresh.containerd_name(ref).split("@")[0] for ref in images}
    assert repos == {
        "ghcr.io/fluxcd/source-controller",
        "ghcr.io/fluxcd/kustomize-controller",
        "ghcr.io/fluxcd/notification-controller",
        "ghcr.io/project-zot/zot",
        "docker.io/library/httpd",
    }


def _layout(tmp_path, *digests):
    (tmp_path / "blobs" / "sha256").mkdir(parents=True)
    (tmp_path / "blobs" / "sha256" / ("a" * 64)).write_text("{}")
    (tmp_path / "oci-layout").write_text('{"imageLayoutVersion": "1.0.0"}')
    manifests = [
        {"mediaType": "application/vnd.oci.image.index.v1+json", "digest": d, "size": 1}
        for d in digests
    ]
    (tmp_path / "index.json").write_text(
        json.dumps({"schemaVersion": 2, "manifests": manifests})
    )
    return tmp_path


def test_an_archive_names_the_pinned_index_for_containerd(tmp_path):
    layout = _layout(tmp_path / "layout", DIGEST)
    out = tmp_path / "image.tar"
    fresh.archive(layout, f"registry:3.1.2@{DIGEST}", out)
    with tarfile.open(out) as tar:
        assert set(tar.getnames()) == {
            "oci-layout",
            "index.json",
            "blobs",
            "blobs/sha256",
            f"blobs/sha256/{'a' * 64}",
        }
        member = tar.extractfile("index.json")
        assert member is not None
        index = json.load(member)
    assert index["manifests"][0]["annotations"] == {
        fresh.CONTAINERD_NAME: f"docker.io/library/registry@{DIGEST}"
    }


@pytest.mark.parametrize(
    ("digests"), [(OTHER,), (DIGEST, OTHER), ()], ids=["other digest", "two", "none"]
)
def test_a_layout_is_flagged_unless_it_holds_only_the_pinned_digest(tmp_path, digests):
    with pytest.raises(ValueError, match="not the pinned"):
        fresh.name_layout(_layout(tmp_path, *digests), f"registry:3.1.2@{DIGEST}")


# --- What the case applies ------------------------------------------------------------


def _docs(files) -> list[dict]:
    return [
        as_object(d, name)
        for name, text in files.items()
        for d in yaml_fast.safe_load_all(text)
        if d
    ]


def test_the_drills_zot_render_loses_its_node_pin_and_keeps_its_claim_and_address():
    docs = _docs(fresh.zot_files(node_pin=False))
    deployments = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Deployment"}
    assert "zot" in deployments
    for doc in deployments.values():
        assert "nodeSelector" not in doc["spec"]["template"]["spec"]
    claims = {
        v["persistentVolumeClaim"]["claimName"]
        for v in deployments["zot"]["spec"]["template"]["spec"]["volumes"]
        if "persistentVolumeClaim" in v
    }
    assert claims == {"zot-data"}
    service = next(d for d in docs if d["kind"] == "Service")
    subnet = ipaddress.ip_network(fresh.kind_config()["networking"]["serviceSubnet"])
    assert ipaddress.ip_address(service["spec"]["clusterIP"]) in subnet


def test_the_prerequisites_hold_the_namespace_and_the_class_and_no_storage_class():
    docs = _docs(fresh.prereq_files())
    named = {(d["kind"], d["metadata"]["name"]) for d in docs}
    assert {("Namespace", "homelab"), ("PriorityClass", "homelab-critical")} <= named
    assert not [d for d in docs if d["kind"] == "StorageClass"]


def test_the_runbooks_zot_render_keeps_its_node_pin_and_holds_no_secret(tmp_path):
    out = tmp_path / "zot"
    assert fresh.main(["zot", "--out", str(out)]) == 0
    files = {p.name: p.read_text() for p in out.iterdir()}
    docs = _docs(files)
    (deployment,) = [d for d in docs if d["kind"] == "Deployment"]
    assert deployment["spec"]["template"]["spec"]["nodeSelector"]
    assert not [d for d in docs if d["kind"] == "Secret"]
    kustomization: dict = as_object(
        yaml_fast.safe_load(files["kustomization.yaml"]), "kustomization.yaml"
    )
    resources = kustomization["resources"]
    assert sorted(resources) == sorted(set(files) - {"kustomization.yaml"})


def test_a_rendered_file_with_nothing_to_drop_is_applied_as_rendered():
    rendered = fresh.render_tag(
        "zot", fresh.placeholder_vars(fresh.secret_keys())
    ).files
    kept = {
        name: text
        for name, text in fresh.zot_files().items()
        if name != "kustomization.yaml"
        and not [d for d in _docs({name: text}) if d["kind"] == "Secret"]
    }
    assert kept
    assert kept == {name: rendered[name] for name in kept}


def test_zots_claim_binds_a_pre_bound_host_path_volume_owned_for_its_pod():
    rendered = fresh.zot_files()
    claim = next(
        d
        for d in _docs(rendered)
        if (d["kind"], d["metadata"]["name"]) == ("PersistentVolumeClaim", "zot-data")
    )
    volumes, dirs = fresh.zot_volumes(rendered)
    assert list(volumes) == ["pv-zot-data.yaml"]
    (pv,) = _docs(volumes)
    assert pv["spec"]["claimRef"] == {"namespace": "homelab", "name": "zot-data"}
    assert pv["spec"]["storageClassName"] == claim["spec"]["storageClassName"]
    assert pv["spec"]["capacity"] == claim["spec"]["resources"]["requests"]
    assert pv["spec"]["accessModes"] == claim["spec"]["accessModes"]
    assert pv["spec"]["hostPath"] == {"path": dirs[0]["path"], "type": "Directory"}
    pod = next(
        d
        for d in _docs(rendered)
        if (d["kind"], d["metadata"]["name"]) == ("Deployment", "zot")
    )["spec"]["template"]["spec"]
    assert dirs[0]["uid"] == pod["securityContext"]["runAsUser"] != 0


def test_an_unmounted_claim_gets_no_volume_and_a_pod_with_no_security_context_gets_root():
    unmounted = {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {"name": "zot-scratch", "namespace": "homelab"},
        "spec": {},
    }
    files = {"pvc-zot-scratch.yaml": yaml.safe_dump(unmounted)}
    for name, text in fresh.zot_files().items():
        docs: list[dict] = [
            as_object(d, name) for d in yaml_fast.safe_load_all(text) if d
        ]
        for doc in docs:
            if doc.get("kind") == "Deployment" and doc["metadata"]["name"] == "zot":
                doc["spec"]["template"]["spec"].pop("securityContext")
        files[name] = yaml.safe_dump_all(docs)
    volumes, dirs = fresh.zot_volumes(files)
    assert list(volumes) == ["pv-zot-data.yaml"]
    assert [(d["uid"], d["gid"]) for d in dirs] == [(0, 0)]


@pytest.mark.parametrize(
    ("drop", "message"),
    [("Deployment", "holds no Deployment"), ("volumes", "mounts no claim")],
)
def test_zot_volumes_is_flagged_without_zots_claim(drop, message):
    files = {}
    for name, text in fresh.zot_files().items():
        docs: list[dict] = [
            as_object(d, name) for d in yaml_fast.safe_load_all(text) if d
        ]
        for doc in docs:
            if doc.get("kind") == "Deployment" and doc["metadata"]["name"] == "zot":
                if drop == "Deployment":
                    doc["metadata"]["name"] = "renamed"
                else:
                    doc["spec"]["template"]["spec"]["volumes"] = []
        files[name] = yaml.safe_dump_all(docs)
    with pytest.raises(ValueError, match=message):
        fresh.zot_volumes(files)


def test_the_volumes_directory_applies_only_manifests_and_lists_each_directory(
    tmp_path,
):
    out = tmp_path / "volumes"
    fresh.write_volumes(out)
    assert sorted(p.name for p in out.iterdir()) == [
        "dirs.txt",
        "pv-zot-data.yaml",
    ]
    pod = next(
        d
        for d in _docs(fresh.zot_files())
        if (d["kind"], d["metadata"]["name"]) == ("Deployment", "zot")
    )["spec"]["template"]["spec"]["securityContext"]
    (pv,) = _docs({"pv": (out / "pv-zot-data.yaml").read_text()})
    uid, gid, path = (out / "dirs.txt").read_text().splitlines()[0].split(" ")
    assert (int(uid), int(gid)) == (pod["runAsUser"], pod["fsGroup"])
    assert path == pv["spec"]["hostPath"]["path"]


def test_the_source_follows_the_roles_own_zot_address_and_names_its_secret():
    source, secret = fresh.break_glass_source(FAKE_KEY)
    assert source["spec"]["url"] == URL
    assert source["spec"]["verify"]["secretRef"]["name"] == secret["metadata"]["name"]
    assert fresh.push_target(source) == {
        "repository": "homelab-manifests",
        "tag": "break-glass",
    }


def test_the_bundle_publishes_only_the_fresh_tag_with_its_marker():
    files = fresh.bundle((fresh.FRESH,), "unused", keep_pvcs=False)
    assert "flux/fresh-drill.yaml" in files
    kinds = {
        d["kind"]
        for d in _docs({k: v for k, v in files.items() if k.startswith("cluster/")})
    }
    assert "Deployment" not in kinds
    assert any(d["metadata"]["name"] == fresh.FRESH_MARKER for d in _docs(files))


# --- The verdict ----------------------------------------------------------------------


def _items(
    *,
    url=URL,
    ready="True",
    verified="True",
    revision="break-glass@sha256:1",
    applied=None,
    marker=True,
):
    items = [
        {
            "kind": "OCIRepository",
            "metadata": {"name": "homelab", "namespace": "flux-system"},
            "spec": {"url": url},
            "status": {
                "artifact": {"revision": revision},
                "conditions": [
                    {"type": "Ready", "status": ready, "message": "m"},
                    {"type": "SourceVerified", "status": verified},
                ],
            },
        },
        {
            "kind": "Kustomization",
            "metadata": {"name": fresh.FRESH, "namespace": "flux-system"},
            "status": {"lastAppliedRevision": revision if applied is None else applied},
        },
    ]
    if marker:
        items.append(
            {
                "kind": "ConfigMap",
                "metadata": {"name": fresh.FRESH_MARKER, "namespace": fresh.FRESH},
            }
        )
    return items


def test_fresh_cluster_is_clean_on_a_verified_bundle_from_the_in_cluster_registry():
    assert fresh.fresh_cluster_problems(_items(), URL, "break-glass") == []


@pytest.mark.parametrize(
    "items",
    [
        _items(url="oci://kind-registry:5000/bg"),
        _items(ready="False"),
        _items(verified="False"),
        _items(revision="bg@sha256:1"),
        _items(applied="break-glass@sha256:0"),
        _items(marker=False),
    ],
    ids=[
        "other registry",
        "not ready",
        "not verified",
        "wrong bundle",
        "not applied",
        "no marker",
    ],
)
def test_fresh_cluster_is_flagged(items):
    assert fresh.fresh_cluster_problems(items, URL, "break-glass")
