"""Guard: bazarr runs on a read-only root as the estate uid, through an image that sets abc's ids.

On a read-only root the LSIO init skips the usermod that applies PUID and PGID, so the derived
image (`k8s/roles/bazarr/templates/Dockerfile.j2`) sets them at build time. Without it bazarr
runs as uid 911 and cannot write subtitles into the media folders, which the estate uid owns.

Run: uv run pytest tests/services/apps/test_bazarr_runs_read_only.py
"""

from lib.estate import shared_vars
from _k8s_render import pod_spec, rendered_build_text, rendered_role_docs

ROLE = "bazarr"


def _container_and_pod() -> tuple[dict, dict]:
    [deployment] = [
        doc for _, _, doc in rendered_role_docs(ROLE) if doc["kind"] == "Deployment"
    ]
    pod = pod_spec(deployment)
    [container] = [c for c in pod["containers"] if c["name"] == ROLE]
    return container, pod


def test_the_container_runs_on_a_read_only_root_with_run_and_tmp_writable() -> None:
    container, pod = _container_and_pod()
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["S6_READ_ONLY_ROOT"] == "1"
    volumes = {v["name"]: v for v in pod["volumes"]}
    mounted = {m["mountPath"]: volumes[m["name"]] for m in container["volumeMounts"]}
    assert mounted["/run"]["emptyDir"]["medium"] == "Memory"
    assert "emptyDir" in mounted["/tmp"]


def test_the_deployment_runs_an_image_that_sets_abc_to_the_estate_ids() -> None:
    estate = shared_vars()
    rendered = rendered_build_text(ROLE)
    assert f"groupmod -o -g {estate['pgid']} abc" in rendered
    assert f"usermod -o -u {estate['puid']} abc" in rendered
    container, _ = _container_and_pod()
    assert "/bazarr:sha-" in container["image"]
