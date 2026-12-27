"""The fresh-cluster case's files, archives and verdict (`fresh_cluster_drill.py`).

Run: uv run pytest scripts/deploy_tools/tests/release/test_fresh_cluster_drill.py
"""

import json
import tarfile

import pytest
from lib import yaml_fast
from lib.json_types import as_object
from deploy_tools import fresh_cluster_drill as fresh

DIGEST = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64
URL = "oci://zot.homelab.svc.cluster.local:5006/homelab-manifests"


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


def _docs(files) -> list[dict]:
    return [
        as_object(d, name)
        for name, text in files.items()
        for d in yaml_fast.safe_load_all(text)
        if d
    ]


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


UID = "uid-1"
RESTORED = {fresh.RESTORED_LABEL: "true"}
OWNED = {**RESTORED, fresh.OWNER_LABEL: fresh.FRESH}


def _obj(kind, name, namespace="flux-system", *, labels=None, uid=UID, **extra):
    metadata = {"name": name, "namespace": namespace, "uid": uid}
    return {"kind": kind, "metadata": {**metadata, "labels": labels or {}}, **extra}


def _ks(name, *, ready="True", applied="", message="", labels=None):
    condition = {"type": "Ready", "status": ready, "message": message}
    status = {"conditions": [condition], "lastAppliedRevision": applied}
    return _obj("Kustomization", name, labels=labels, status=status)


def _claim(labels, uid=UID):
    return _obj(
        "PersistentVolumeClaim", fresh.CLAIM, fresh.FRESH, labels=labels, uid=uid
    )


def _items(
    *,
    url=URL,
    ready="True",
    verified="True",
    revision="break-glass@sha256:1",
    applied=None,
    marker=True,
    stateful="True",
    plumbing="True",
    adopter="homelab",
    claim=OWNED,
    uid=UID,
    secret=fresh.FIXTURE_KEY,
):
    source = {
        "artifact": {"revision": revision},
        "conditions": [{"type": "Ready", "status": ready, "message": "m"}]
        + ([{"type": "SourceVerified", "status": verified}] if verified else []),
    }
    applied = revision if applied is None else applied
    items = [
        _obj("OCIRepository", "homelab", spec={"url": url}, status=source),
        _ks(fresh.FRESH, ready=stateful, applied=applied),
        _ks(fresh.PLUMBING, ready=plumbing, labels={fresh.OWNER_LABEL: adopter}),
        _claim(claim, uid),
        _obj("Secret", "homelab-cluster-vars", data={secret: "b24="}),
    ]
    if marker:
        items.append(_obj("ConfigMap", fresh.FRESH_MARKER, fresh.FRESH))
    return items


def _judged(**change):
    return fresh.fresh_cluster_problems(_items(**change), URL, "break-glass", UID)


def test_fresh_cluster_is_clean_on_a_verified_bundle_that_adopted_the_standins_claim():
    assert _judged() == []


@pytest.mark.parametrize(
    ("change", "expect"),
    [
        ({"url": "oci://kind-registry:5000/bg"}, "does not follow"),
        ({"ready": "False"}, "OCIRepository homelab is not Ready"),
        ({"verified": "False"}, "SourceVerified"),
        ({"verified": "Unknown"}, "SourceVerified"),
        ({"verified": None}, "SourceVerified"),
        ({"revision": "bg@sha256:1"}, "is not the break-glass bundle's"),
        ({"applied": "break-glass@sha256:0"}, "has not applied"),
        ({"marker": False}, "is missing"),
        ({"stateful": "False"}, "Kustomization fresh-drill is not Ready"),
        ({"plumbing": "False"}, "Kustomization fresh-plumbing is not Ready"),
        ({"adopter": "kubectl"}, "not adopted by the root"),
        ({"claim": {fresh.OWNER_LABEL: fresh.FRESH}}, "lost the stand-in's label"),
        ({"uid": "uid-2"}, "uid changed"),
        ({"claim": RESTORED}, "is not owned by"),
        ({"secret": "other"}, "holds no"),
    ],
)
def test_fresh_cluster_is_flagged(change, expect):
    assert any(expect in problem for problem in _judged(**change))


def test_before_root_is_clean_when_only_the_standin_wrote_the_claim():
    assert fresh.before_root_problems([_claim(RESTORED)]) == []


def test_before_root_flags_a_claim_the_root_created_first():
    problems = fresh.before_root_problems([_claim(OWNED), _ks(fresh.FRESH)])
    assert any("already carries" in p for p in problems)
    assert any("exists before the root" in p for p in problems)


@pytest.mark.parametrize(
    ("ready", "message", "expect"),
    [
        ("True", "", "Ready without the sops-age Secret"),
        ("False", "timeout", "not on decryption"),
    ],
)
def test_no_decrypt_is_flagged_unless_cluster_vars_fails_on_decryption(
    ready, message, expect
):
    held = [_ks("cluster-vars", ready=ready, message=message)]
    assert any(expect in p for p in fresh.no_decrypt_problems(held))


def test_no_decrypt_is_clean_on_a_decryption_failure():
    message = "failed to decrypt: sops-age not found"
    held = [_ks("cluster-vars", ready="False", message=message)]
    assert fresh.no_decrypt_problems(held) == []
