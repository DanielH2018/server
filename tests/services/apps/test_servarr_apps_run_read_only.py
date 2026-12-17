"""Guard: sonarr, radarr and lidarr run on a read-only root, through images that bake the estate uid.

On a read-only root the LSIO init skips the usermod that applies PUID and PGID, and every
DOCKER_MODS entry. So each role builds its image from `templates/Dockerfile.j2`, which sets
abc's ids at build time, and sonarr's and radarr's also carry striptracks and its packages.

Run: uv run pytest tests/services/apps/test_servarr_apps_run_read_only.py
"""

import pytest

from lib.estate import shared_vars
from _k8s_render import pod_spec, rendered_build_text, rendered_role_docs

APPS = ("sonarr", "radarr", "lidarr")
STRIPTRACKS_APPS = ("sonarr", "radarr")


def _container_and_pod(app: str) -> tuple[dict, dict]:
    [deployment] = [
        doc for _, _, doc in rendered_role_docs(app) if doc["kind"] == "Deployment"
    ]
    pod = pod_spec(deployment)
    [container] = [c for c in pod["containers"] if c["name"] == app]
    return container, pod


@pytest.mark.parametrize("app", APPS)
def test_the_container_runs_on_a_read_only_root_with_run_and_tmp_writable(
    app: str,
) -> None:
    container, pod = _container_and_pod(app)
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["S6_READ_ONLY_ROOT"] == "1"
    assert env["TMPDIR"] == "/tmp"
    volumes = {v["name"]: v for v in pod["volumes"]}
    mounted = {m["mountPath"]: volumes[m["name"]] for m in container["volumeMounts"]}
    assert mounted["/run"]["emptyDir"]["medium"] == "Memory"
    assert "emptyDir" in mounted["/tmp"]


@pytest.mark.parametrize("app", APPS)
def test_the_deployment_runs_an_image_that_sets_abc_to_the_estate_ids(
    app: str,
) -> None:
    estate = shared_vars()
    rendered = rendered_build_text(app)
    assert f"groupmod -o -g {estate['pgid']} abc" in rendered
    assert f"usermod -o -u {estate['puid']} abc" in rendered
    container, _ = _container_and_pod(app)
    assert f"/{app}:sha-" in container["image"]


@pytest.mark.parametrize("app", STRIPTRACKS_APPS)
def test_the_image_carries_striptracks_and_its_packages(app: str) -> None:
    rendered = rendered_build_text(app)
    assert "FROM ghcr.io/linuxserver/mods:radarr-striptracks@sha256:" in rendered
    assert "COPY --from=striptracks /usr/local/bin/ /usr/local/bin/" in rendered
    assert "apk add --no-cache mkvtoolnix sqlite" in rendered
