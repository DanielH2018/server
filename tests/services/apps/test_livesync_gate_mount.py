"""Traefik's LiveSync token gate: the file provider reads a path the pod mounts.

The provider names `/etc/traefik-file/livesync-gate.yml`, which only the Secret's volume
supplies. Traefik does not report a provider path that nothing mounts.
"""

from lib import yaml_fast
from lib.json_types import as_object

from _k8s_render import render_role_template, traefik_static_config


def test_the_file_provider_reads_from_the_gate_secrets_mount() -> None:
    deployment: dict = as_object(
        yaml_fast.safe_load(render_role_template("traefik", "deployment.yaml")),
        "deployment.yaml",
    )
    pod = deployment["spec"]["template"]["spec"]
    (volume,) = [
        v["name"]
        for v in pod["volumes"]
        if v.get("secret", {}).get("secretName") == "traefik-livesync-gate"
    ]
    traefik = next(c for c in pod["containers"] if c["name"] == "traefik")
    (path,) = [m["mountPath"] for m in traefik["volumeMounts"] if m["name"] == volume]
    providers = traefik_static_config()["providers"]
    assert providers["file"]["filename"].startswith(f"{path}/")
