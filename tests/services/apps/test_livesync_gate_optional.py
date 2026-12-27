"""Traefik's LiveSync token gate: the file provider, its mount and its volume go together.

The provider names `/etc/traefik-file/livesync-gate.yml`, which only the Secret's volume
supplies. Gating one without the other leaves Traefik reading a path nothing mounts.

`tests/k8s/flux/test_staging_opt_out_flags_render.py` holds that the flag defaults on.
"""

import pytest

from lib import yaml_fast
from lib.json_types import as_object

from _k8s_render import render_role_template, traefik_static_config

_ROLE = "traefik"
_FLAG = "traefik_k8s_manage_livesync_gate"
_MOUNT_PATH = "/etc/traefik-file"


def _render(template: str, manage: bool) -> str:
    return render_role_template(_ROLE, template, {_FLAG: manage})


def _pod_spec(manage: bool) -> dict:
    deployment: dict = as_object(
        yaml_fast.safe_load(_render("deployment.yaml", manage)), "deployment.yaml"
    )
    return deployment["spec"]["template"]["spec"]


def _static_config(manage: bool) -> dict:
    return traefik_static_config({_FLAG: manage})


def test_the_file_provider_is_declared_with_the_gate_on_and_gone_with_it_off() -> None:
    providers = _static_config(True)["providers"]
    assert providers["file"]["filename"].startswith(_MOUNT_PATH)

    providers = _static_config(False)["providers"]
    assert "file" not in providers
    # kubernetesCRD is what every IngressRoute depends on; gating the file provider must not take
    # the providers block.
    assert "kubernetesCRD" in providers


@pytest.mark.parametrize("manage", [True, False])
def test_the_provider_and_its_mount_are_gated_together(manage: bool) -> None:
    """Half-gating leaves Traefik reading a path nothing mounts, which it does not report."""
    pod = _pod_spec(manage)
    assert manage == ("traefik-livesync-gate" in {v["name"] for v in pod["volumes"]})
    traefik = next(c for c in pod["containers"] if c["name"] == "traefik")
    mounted = {m["mountPath"] for m in traefik["volumeMounts"]}
    declares_provider = "file" in _static_config(manage)["providers"]
    assert declares_provider == (_MOUNT_PATH in mounted), (
        f"the file provider and its {_MOUNT_PATH} mount disagree with {_FLAG}={manage}"
    )
