"""k3s-pi's manifest: the Plan that upgrades k3s on daniel-pi5, last and with nothing waiting."""

from lib import yaml_fast
from lib.json_types import as_object
from renderer.builders.payload import role_file
from renderer.builders.role import Context, Manifest

NODE = "daniel-pi5"


# DECIDED: daniel-pi5's Plan is a tag of its own, and no object here judges its Job, so nothing
# waits for a Pi that is off, full or failing. Flux reads a Plan as healthy whatever its Job
# does, unless the tag has `flux_health_check_exprs`. Never add them here.
def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {"plan.yaml": [plan(ctx)]}


def plan(ctx: Context) -> Manifest:
    """The Plan `k3s-pi`, at the pin and the pause list `system-upgrade` holds.

    An empty `system_upgrade_nodes` pauses it too. Its Job has no deadline and its pod tolerates
    a node that is down, so for a Pi that is off the pod waits on it and starts when it returns.
    A deadline would end the wait in a failed Job, which SUC does not run again. It neither
    cordons nor drains, as the other two Plans.
    """
    pins = as_object(
        yaml_fast.safe_load(role_file(ctx, "defaults/main.yml", role="system-upgrade")),
        "system-upgrade's defaults/main.yml",
    )
    script = role_file(ctx, "files/k3s_pi_upgrade.sh")

    def step(mode: str, env: Manifest) -> Manifest:
        return {
            # No tag: SUC adds the Plan's version as one.
            "image": "rancher/k3s-upgrade",
            "command": ["sh", "-c"],
            "args": [script, "k3s_pi_upgrade.sh", mode],
            "envs": [env],
        }

    node_name = {"fieldRef": {"fieldPath": "spec.nodeName"}}
    return {
        "apiVersion": "upgrade.cattle.io/v1",
        "kind": "Plan",
        "metadata": {"name": "k3s-pi", "namespace": "system-upgrade"},
        "spec": {
            "concurrency": 1,
            "version": pins["k3s_version"],
            "serviceAccountName": "k3s-plan",
            "jobActiveDeadlineSecs": 0,
            "nodeSelector": {
                "matchExpressions": [
                    {
                        "key": "kubernetes.io/hostname",
                        "operator": "In",
                        "values": [
                            NODE if pins["system_upgrade_nodes"] else "no-node-selected"
                        ],
                    },
                    {"key": "homelab/k3s-upgrade-paused", "operator": "DoesNotExist"},
                ]
            },
            "tolerations": [
                {
                    "key": "homelab/host",
                    "operator": "Equal",
                    "value": NODE,
                    "effect": "NoSchedule",
                },
                {"key": "node.kubernetes.io/not-ready", "operator": "Exists"},
                {"key": "node.kubernetes.io/unreachable", "operator": "Exists"},
            ],
            "prepare": step("prepare", {"name": "NODE_NAME", "valueFrom": node_name}),
            "upgrade": step(
                "upgrade",
                {"name": "K3S_SHA256", "value": pins["k3s_binary_sha256_arm64"]},
            ),
        },
    }
