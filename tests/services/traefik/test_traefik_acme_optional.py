"""Traefik's `fix-acme-permissions` init container ships with ACME and goes with it.

`tests/k8s/flux/test_staging_opt_out_flags_render.py` holds that the flag defaults on.
"""

from lib import yaml_fast
from lib.json_types import as_object

from _k8s_render import render_role_template


def _init_containers(manage_acme: bool) -> list[str]:
    text = render_role_template(
        "traefik", "deployment.yaml", {"traefik_k8s_manage_acme": manage_acme}
    )
    deployment: dict = as_object(yaml_fast.safe_load(text), "deployment.yaml")
    pod = deployment["spec"]["template"]["spec"]
    return [c["name"] for c in pod["initContainers"]]


def test_acme_init_container_ships_with_acme_on_and_not_with_it_off() -> None:
    assert "fix-acme-permissions" in _init_containers(True)
    names = _init_containers(False)
    assert "fix-acme-permissions" not in names
    assert names, (
        "gating ACME must not empty initContainers — crowdsec's still belongs there"
    )
