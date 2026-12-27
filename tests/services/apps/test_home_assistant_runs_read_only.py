"""home-assistant's init container and its s6 root match the uid its image bakes into abc.

test_arr_apps_run_read_only.py holds the image's ids and the read-only root.

Run: uv run pytest tests/services/apps/test_home_assistant_runs_read_only.py
"""

from lib.estate import shared_vars
from _k8s_render import pod_spec, rendered_role_docs

ROLE = "home-assistant"


def _pod() -> dict:
    deployments = [
        doc for _, _, doc in rendered_role_docs(ROLE) if doc["kind"] == "Deployment"
    ]
    assert len(deployments) == 1, f"{len(deployments)} Deployments in {ROLE}'s render"
    return pod_spec(deployments[0])


def test_config_install_runs_as_the_estate_uid_and_gid() -> None:
    estate = shared_vars()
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
