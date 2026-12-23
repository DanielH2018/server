"""Guard: home-assistant runs on a read-only root, through an image that does the init's root writes.

The LSIO init renames the image's Python tree into place, adds abc to `lsio` and sets abc's ids
from PUID and PGID, all outside /config. On a read-only root each of those fails or is skipped,
so the derived image (`k8s/roles/home-assistant/templates/Dockerfile.j2`) does them at build
time. Every guard reads the RENDERED Dockerfile and Deployment.

Run: uv run pytest tests/services/apps/test_home_assistant_runs_read_only.py
"""

from lib.estate import shared_vars
from _k8s_render import pod_spec, rendered_build_text, rendered_role_docs

ROLE = "home-assistant"


def _pod() -> dict:
    deployments = [
        doc for _, _, doc in rendered_role_docs(ROLE) if doc["kind"] == "Deployment"
    ]
    assert len(deployments) == 1, f"{len(deployments)} Deployments in {ROLE}'s render"
    return pod_spec(deployments[0])


def test_the_container_runs_on_a_read_only_root_with_run_and_tmp_writable() -> None:
    pod = _pod()
    [container] = [c for c in pod["containers"] if c["name"] == ROLE]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["S6_READ_ONLY_ROOT"] == "1"
    volumes = {v["name"]: v for v in pod["volumes"]}
    mounted = {m["mountPath"]: volumes[m["name"]] for m in container["volumeMounts"]}
    assert mounted["/run"]["emptyDir"]["medium"] == "Memory"
    assert "emptyDir" in mounted["/tmp"]


def test_abc_and_config_install_share_the_estate_uid_and_gid() -> None:
    estate = shared_vars()
    rendered = rendered_build_text(ROLE)
    assert f"groupmod -o -g {estate['pgid']} abc" in rendered
    assert f"usermod -o -u {estate['puid']} abc" in rendered
    [install] = [c for c in _pod()["initContainers"] if c["name"] == "config-install"]
    assert install["securityContext"]["runAsUser"] == estate["puid"]
    assert install["securityContext"]["runAsGroup"] == estate["pgid"]


def test_root_s6_can_drop_to_abc_and_signal_it() -> None:
    [container] = [c for c in _pod()["containers"] if c["name"] == ROLE]
    capabilities = container["securityContext"]["capabilities"]
    assert capabilities["drop"] == ["ALL"]
    assert set(capabilities["add"]) == {
        "CHOWN",
        "SETUID",
        "SETGID",
        "FOWNER",
        "DAC_OVERRIDE",
        "KILL",
    }
