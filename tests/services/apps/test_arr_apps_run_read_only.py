"""Guard: the LSIO media apps run on a read-only root, through images that bake the estate uid.

On a read-only root the LSIO init skips the usermod that applies PUID and PGID, and every
DOCKER_MODS entry. So each role builds its image from `templates/Dockerfile.j2`, which sets
abc's ids at build time, and sonarr's and radarr's also carry striptracks from the mod's image.

Run: uv run pytest tests/services/apps/test_arr_apps_run_read_only.py
"""

import re

import pytest

from lib.estate import shared_vars
from _k8s_render import pod_spec, rendered_build_text, rendered_role_docs

SERVARR_APPS = ("sonarr", "radarr", "lidarr")
APPS = ("bazarr", "qbittorrent", *SERVARR_APPS)
STRIPTRACKS_APPS = ("sonarr", "radarr")
STRIPTRACKS_MOD = "ghcr.io/linuxserver/mods:radarr-striptracks"
_STAGE = re.compile(r"^FROM\s+(?P<ref>\S+)\s+AS\s+(?P<name>\S+)", re.MULTILINE | re.I)


def _container_and_pod(app: str) -> tuple[dict, dict]:
    [deployment] = [
        doc for _, _, doc in rendered_role_docs(app) if doc["kind"] == "Deployment"
    ]
    pod = pod_spec(deployment)
    [container] = [c for c in pod["containers"] if c["name"] == app]
    return container, pod


def _env(container: dict) -> dict:
    return {e["name"]: e.get("value") for e in container["env"]}


@pytest.mark.parametrize("app", APPS)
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


@pytest.mark.parametrize("app", SERVARR_APPS)
def test_the_temp_dir_is_on_the_disk_backed_tmp(app: str) -> None:
    """The image's TMPDIR sits on the 64Mi /run, and the backup copies the database there."""
    container, _ = _container_and_pod(app)
    assert _env(container)["TMPDIR"] == "/tmp"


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
def test_the_image_copies_from_a_digest_pinned_striptracks_stage(app: str) -> None:
    rendered = rendered_build_text(app)
    stages = {
        m["name"]: m["ref"]
        for m in _STAGE.finditer(rendered)
        if m["ref"].startswith(f"{STRIPTRACKS_MOD}@sha256:")
    }
    assert stages, f"{app}'s Dockerfile has no stage built from {STRIPTRACKS_MOD}"
    copies = re.findall(r"^COPY\s+--from=(\S+)\s", rendered, re.MULTILINE)
    assert set(stages) & set(copies), f"{app}'s image copies nothing from {stages}"
