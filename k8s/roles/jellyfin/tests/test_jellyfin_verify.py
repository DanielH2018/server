"""jellyfin's two Jobs: the verify script fails each broken check.

The script tests run the Job's entry point against a temporary device and library. The render
tests render a copy of the jellyfin role, so a test can edit the copy and leave the tree alone.
ADR-0020 records the decision.
The cap script's own tests are in test_jellyfin_snapshot_cap.py.

Run: uv run pytest k8s/roles/jellyfin/tests/test_jellyfin_verify.py
"""

import shutil

import pytest

import flux_job_verify
import jellyfin_verify
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_lookups import cross_role_files
from lib.k8s_roles import K8S_ROLES
from lib.repo_paths import BUILDER_FILE
from renderer import shadow_diff
from renderer.renderer_lib import cluster
from renderer.renderer_lib.context import load_stubs
from lib.tag_kinds import VERIFY

TAG = "jellyfin"


def _library(tmp_path, roots=("tv", "movies")):
    data = tmp_path / "data"
    for root in roots:
        (data / root).mkdir(parents=True)
    if "tv" in roots:
        (data / "tv" / "Show" / "Season 01").mkdir(parents=True)
        (data / "tv" / "Show" / "Season 01" / "e01.mkv").write_bytes(b"\x1a" * 2048)
    return data


def _env(tmp_path, device=None, data=None) -> dict[str, str]:
    if device is None:
        device = tmp_path / "renderD128"
        device.write_text("")
    if data is None:
        data = _library(tmp_path)
    return {"VERIFY_DEVICE": str(device), "VERIFY_DATA": str(data)}


def _main(env: dict[str, str]) -> int:
    """Run the Job's entry point as its `__main__` block does."""
    return flux_job_verify.main(
        "jellyfin-verify", jellyfin_verify.__doc__, jellyfin_verify.run, [], env
    )


def test_a_present_device_and_a_library_at_the_right_depth_pass(tmp_path, capsys):
    assert _main(_env(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "renderD128 opens" in out
    assert "read 1024 bytes of" in out
    assert "e01.mkv" in out


def test_a_missing_render_node_fails_the_job(tmp_path, capsys):
    assert _main(_env(tmp_path, device=tmp_path / "absent")) == 1
    assert "cannot open the render node" in capsys.readouterr().err


def test_a_missing_library_root_fails_the_job(tmp_path, capsys):
    data = _library(tmp_path, roots=("tv",))
    assert _main(_env(tmp_path, data=data)) == 1
    assert "the library roots ['movies'] are not under" in capsys.readouterr().err


def test_the_volume_root_mounted_in_place_of_media_fails_the_job(tmp_path, capsys):
    """The B5 mistake: the roots exist one level down, and `torrents` sits beside them."""
    data = _library(tmp_path)
    (data / "torrents").mkdir()
    assert _main(_env(tmp_path, data=data)) == 1
    assert "mounts the volume root" in capsys.readouterr().err


def test_a_library_with_no_file_to_read_fails_the_job(tmp_path, capsys):
    data = tmp_path / "data"
    for root in ("tv", "movies"):
        (data / root).mkdir(parents=True)
    assert _main(_env(tmp_path, data=data)) == 1
    assert "no .mkv file under" in capsys.readouterr().err


def test_an_unreadable_library_file_fails_the_job(tmp_path, capsys):
    data = _library(tmp_path)
    sample = data / "tv" / "Show" / "Season 01" / "e01.mkv"
    sample.unlink()
    # A dangling symlink: the walk lists it, and opening it raises as an IO error would.
    sample.symlink_to(tmp_path / "gone.mkv")
    assert _main(_env(tmp_path, data=data)) == 1
    assert "cannot read" in capsys.readouterr().err


@pytest.fixture(scope="module")
def stubs(tmp_path_factory):
    path = tmp_path_factory.mktemp("stubs") / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(path)]) == 0
    return load_stubs(path)


def _flip(stubs, roles_dir, **overrides) -> dict[str, list[dict]]:
    """The `jellyfin-verify` documents a copy of the role renders."""
    shutil.copytree(K8S_ROLES / TAG, roles_dir / TAG)
    rendered = cluster.render_tag(TAG, {**stubs, **overrides}, roles=roles_dir)
    return {
        f"{TAG}-verify": [
            as_object(doc, f"{name} manifest")
            for name, text in sorted(rendered.kinds[VERIFY].items())
            if name != "kustomization.yaml"
            for doc in yaml_fast.safe_load_all(text)
            if doc
        ]
    }


@pytest.fixture(scope="module")
def flipped(stubs, tmp_path_factory) -> dict[str, list[dict]]:
    return _flip(stubs, tmp_path_factory.mktemp("roles"))


def _job(flipped, prefix: str) -> dict:
    (job,) = [
        doc
        for doc in flipped[f"{TAG}-verify"]
        if doc["kind"] == "Job" and doc["metadata"]["name"].startswith(prefix)
    ]
    return job


def test_the_verify_job_runs_as_jellyfin_with_its_device_and_the_library_mount(
    flipped,
):
    pod = _job(flipped, "jellyfin-verify-")["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    assert pod["securityContext"]["runAsUser"] == 1000
    assert pod["securityContext"]["supplementalGroups"] == [993]
    assert container["resources"]["limits"]["devic.es/dri"] == "1"
    media = [
        (m["mountPath"], m["subPath"], m["readOnly"])
        for m in container["volumeMounts"]
        if m["name"] == "media"
    ]
    assert media == [("/data", "media", True)]
    assert pod["automountServiceAccountToken"] is False
    flux: dict = as_object(
        yaml_fast.safe_load((K8S_ROLES / "flux/defaults/main.yml").read_text()),
        "flux/defaults/main.yml",
    )
    assert container["image"] == flux["flux_job_image"]


def test_the_cap_job_carries_the_cap_as_longhorn_stores_it(flipped):
    """Named member: 2 x 8Gi in bytes, a string, so the derived default was evaluated."""
    pod = _job(flipped, "jellyfin-snapshot-cap-")["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    env = {e["name"]: e["value"] for e in container["env"]}
    assert env["CAP_MAX_SIZE"] == "17179869184"
    assert (env["CAP_NAMESPACE"], env["CAP_CLAIM"]) == ("homelab", "jellyfin-config")
    assert pod["serviceAccountName"] == "jellyfin-snapshot-cap"


def test_the_cap_job_mounts_its_token(flipped):
    """The cap calls the API server with its own account's grant, so its pod mounts a token."""
    pod = _job(flipped, "jellyfin-snapshot-cap-")["spec"]["template"]["spec"]
    assert pod.get("automountServiceAccountToken", True) is True
    (container,) = pod["containers"]
    assert {
        "name": "SSL_CERT_FILE",
        "value": "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt",
    } in container["env"]


def test_only_the_cap_account_holds_a_role(flipped):
    """The verify Job's account stays tokenless and ungranted; the patch grant is the cap's."""
    subjects = {
        s["name"]
        for doc in flipped[f"{TAG}-verify"]
        if doc["kind"] == "RoleBinding"
        for s in doc["subjects"]
    }
    assert subjects == {"jellyfin-snapshot-cap"}


def test_the_jobs_read_no_other_roles_file():
    """A role's bundle re-renders, and Flux redeploys it, when a file it reads in another
    role changes.

    The Jobs take `flux_job_image` and `flux_job_connect` from the renderer, so neither a bump
    of that pin nor an edit to the helper redeploys jellyfin.
    """
    source = (K8S_ROLES / TAG / BUILDER_FILE).read_text()
    assert "role_file(" in source
    assert cross_role_files(source) == []


def test_a_deployment_change_renames_both_jobs(stubs, tmp_path):
    """A new jellyfin image changes the Deployment, so Flux runs both renamed Jobs again."""
    images = (
        "lscr.io/linuxserver/jellyfin:10.11.11",
        "lscr.io/linuxserver/jellyfin:10.11.12",
    )
    names = [
        sorted(
            doc["metadata"]["name"]
            for doc in _flip(stubs, tmp_path / str(i), jellyfin_k8s_image=image)[
                f"{TAG}-verify"
            ]
            if doc["kind"] == "Job"
        )
        for i, image in enumerate(images)
    ]
    assert len(names[0]) == 2
    assert set(names[0]).isdisjoint(names[1])
