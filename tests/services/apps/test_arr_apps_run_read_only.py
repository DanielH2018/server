"""Guard: the LSIO apps run on a read-only root, under the uid that owns their files.

On a read-only root the LSIO init skips the usermod that applies PUID and PGID, and every
DOCKER_MODS entry. The *arr apps therefore start their own program as that uid, on the
upstream image, without the init. The apps that keep the init build their image from
`templates/Dockerfile.j2`, which sets abc's ids at build time.

Run: uv run pytest tests/services/apps/test_arr_apps_run_read_only.py
"""

import pytest

from lib.estate import shared_vars
from _k8s_render import pod_spec, rendered_build_text, rendered_role_docs

ARR_APPS = ("sonarr", "radarr", "lidarr", "prowlarr")
INIT_APPS = ("home-assistant", "qbittorrent")
# Each app that starts its own program, mapped to the uid that owns its config claim.
DIRECT_START = {
    **dict.fromkeys(ARR_APPS, int(shared_vars()["puid"])),
    "prowlarr": 911,
}


def _container_and_pod(app: str) -> tuple[dict, dict]:
    [deployment] = [
        doc
        for _, _, doc in rendered_role_docs(app)
        if doc["kind"] == "Deployment" and doc["metadata"]["name"] == app
    ]
    pod = pod_spec(deployment)
    [container] = [c for c in pod["containers"] if c["name"] == app]
    return container, pod


def _env(container: dict) -> dict:
    return {e["name"]: e.get("value") for e in container["env"]}


@pytest.mark.parametrize("app", INIT_APPS)
def test_the_container_runs_on_a_read_only_root_with_run_and_tmp_writable(
    app: str,
) -> None:
    container, pod = _container_and_pod(app)
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert _env(container)["S6_READ_ONLY_ROOT"] == "1"
    volumes = {v["name"]: v for v in pod["volumes"]}
    mounted = {m["mountPath"]: volumes[m["name"]] for m in container["volumeMounts"]}
    assert mounted["/run"]["emptyDir"]["medium"] == "Memory"
    assert "emptyDir" in mounted["/tmp"]


@pytest.mark.parametrize("app", DIRECT_START)
def test_the_app_starts_its_own_program_on_the_upstream_image(app: str) -> None:
    """A built image, or the image's own init, would bring back the root start."""
    container, pod = _container_and_pod(app)
    assert container["image"].startswith(f"lscr.io/linuxserver/{app}:")
    assert container["command"][0].startswith("/app/")
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["runAsUser"] == DIRECT_START[app]
    mounted = {m["mountPath"]: m["name"] for m in container["volumeMounts"]}
    [tmp] = [v for v in pod["volumes"] if v["name"] == mounted["/tmp"]]
    assert "emptyDir" in tmp


@pytest.mark.parametrize("app", DIRECT_START)
def test_an_empty_config_claim_is_writable_by_the_app(app: str) -> None:
    """No init chowns the claim, so only fsGroup makes a restored or new one writable."""
    container, pod = _container_and_pod(app)
    assert (
        pod["securityContext"]["fsGroup"] == container["securityContext"]["runAsGroup"]
    )


@pytest.mark.parametrize("app", ARR_APPS)
def test_the_temp_dir_is_on_the_disk_backed_tmp(app: str) -> None:
    """The image's TMPDIR is a directory only its init makes, and the backup writes there."""
    container, _ = _container_and_pod(app)
    assert _env(container)["TMPDIR"] == "/tmp"


@pytest.mark.parametrize("app", ("code-server", *INIT_APPS))
def test_the_deployment_runs_an_image_that_sets_abc_to_the_estate_ids(
    app: str,
) -> None:
    # fact: k8s/roles/code-server/CLAUDE.md#The root filesystem is read-only; the image owns abc's uid, and packages install at build time
    estate = shared_vars()
    rendered = rendered_build_text(app)
    assert f"groupmod -o -g {estate['pgid']} abc" in rendered
    assert f"usermod -o -u {estate['puid']} abc" in rendered
    container, _ = _container_and_pod(app)
    assert f"/{app}:sha-" in container["image"]
