"""Traefik's `fix-acme-permissions` init container runs before the edge starts."""

from lib import yaml_fast
from lib.json_types import as_object

from _k8s_render import render_role_template


def test_the_acme_init_container_ships() -> None:
    deployment: dict = as_object(
        yaml_fast.safe_load(render_role_template("traefik", "deployment.yaml")),
        "deployment.yaml",
    )
    pod = deployment["spec"]["template"]["spec"]
    assert "fix-acme-permissions" in [c["name"] for c in pod["initContainers"]]
