"""system-upgrade's manifests: the three k3s Plans, the gates' identity and the namespace fence.

The controller and the Plan CRD are vendored files under `files/upstream/`, which the
renderer attaches to the tag as they are.
"""

from renderer.builders.payload import role_file, role_scripts
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest_job import (
    NOBODY,
    SERVICE_ACCOUNT_CA,
    VERIFY_KIND,
    named_job,
    script_configmap,
    script_container,
)

NAMESPACE = "system-upgrade"
# Every Plan names this account in `serviceAccountName`, because SUC's own `system-upgrade`
# account cannot read Longhorn. SUC hashes `serviceAccountName` into the Plan's `latestHash`,
# so a change of this name re-runs the Jobs on every selected node. The Role's name and
# rules are not hashed.
ACCOUNT = "k3s-plan"
PI = "daniel-pi5"
# No tag: SUC adds the Plan's version as one.
UPGRADE_IMAGE = "rancher/k3s-upgrade"
RBAC = "rbac.authorization.k8s.io"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    # The agent Plan selects the listed nodes that carry no control-plane label. SUC starts
    # both Plans' Jobs when they resolve, and the agent's `prepare` first waits for the
    # server Plan, so the agent's deadline covers the server's 60 minutes plus 30 for
    # Longhorn's recovery and its own upgrade. A fail-fast `prepare` is not an option: SUC's
    # Job allows a few failed pods, and the last one ends in `JobFailed` within minutes.
    agent = {"key": "node-role.kubernetes.io/control-plane", "operator": "DoesNotExist"}
    server = {
        "key": "node-role.kubernetes.io/control-plane",
        "operator": "In",
        "values": ["true"],
    }
    return {
        "networkpolicy.yaml": [default_deny_ingress()],
        "plan-k3s-agent.yaml": [
            gated_plan(ctx, "agent", agent, ctx["system_upgrade_agent_deadline_secs"])
        ],
        "plan-k3s-server.yaml": [
            gated_plan(
                ctx, "server", server, ctx["system_upgrade_server_deadline_secs"]
            )
        ],
        "rbac.yaml": rbac(),
    }


# DECIDED: daniel-pi5's Plan is deferred, and `verify` writes no Job for daniel-pi5, so nothing
# waits for a Pi that is off, full or failing. `flux_health_check_exprs` reaches `<tag>` alone,
# and Flux reads a Plan with no such expression as healthy whatever its Job does.
def deferred(ctx: Context) -> dict[str, list[Manifest]]:
    """`system-upgrade-deferred`: the Plan `k3s-pi`, applied once the other two are Complete."""
    return {"plan-k3s-pi.yaml": [pi_plan(ctx)]}


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """`system-upgrade-verify`: one Job per node in `system_upgrade_nodes`, and their script.

    Each Job hashes its node's k3s binary against the pin, because SUC pulls the upgrade image by
    tag. The script comes from this ConfigMap, not the host's
    `/usr/lib/homelab/`, because the Job census admits only a mounted ConfigMap's script; only
    the binary arrives by hostPath, read-only. Each spec carries its node, `k3s_version` and
    `k3s_binary_sha256_amd64`, so a pin bump renames every Job and Flux runs them again.
    A Job that fails turns `flux/system-upgrade-verify` red, which holds promotion.

    The pod dials the API server only, which no NetworkPolicy fences, and reads its Node as
    `k3s-plan`, whose ClusterRole grants `get` on nodes.
    """
    script = "system_upgrade_verify.py"
    binary = "/host/usr/local/bin/k3s"
    configmap = script_configmap(
        NAMESPACE,
        "system-upgrade-verify",
        role_scripts(ctx, f"files/{script}"),
    )
    docs = [configmap]
    for node in ctx["system_upgrade_nodes"] or []:
        env = [
            {"name": "NODE_NAME", "value": node},
            {"name": "K3S_VERSION", "value": ctx["k3s_version"]},
            {"name": "K3S_SHA256", "value": ctx["k3s_binary_sha256_amd64"]},
            {"name": "K3S_BINARY", "value": binary},
            # The API server's certificate is signed by the cluster CA the token mount carries.
            {"name": "SSL_CERT_FILE", "value": SERVICE_ACCOUNT_CA},
        ]
        # k3s installs the binary 0755, so uid 65534 can read it.
        mount = {"name": "k3s-binary", "mountPath": binary, "readOnly": True}
        spec = {
            # A flaky check fails rather than passing on a retry.
            "backoffLimit": 0,
            "activeDeadlineSeconds": 180,
            "template": {
                "metadata": {"labels": {"app": "system-upgrade-verify"}},
                "spec": {
                    "serviceAccountName": ACCOUNT,
                    # The Job reads its Node through the API, so its pod mounts the token.
                    "automountServiceAccountToken": True,
                    "restartPolicy": "Never",
                    "enableServiceLinks": False,
                    "nodeSelector": {"kubernetes.io/hostname": node},
                    "securityContext": NOBODY,
                    "containers": [
                        script_container(
                            ctx, "verify", "/verify", script, env, mounts=[mount]
                        )
                    ],
                    "volumes": [
                        {
                            "name": "script",
                            "configMap": {"name": configmap["metadata"]["name"]},
                        },
                        {
                            "name": "k3s-binary",
                            "hostPath": {"path": "/usr/local/bin/k3s", "type": "File"},
                        },
                    ],
                },
            },
        }
        docs.append(
            named_job(NAMESPACE, f"system-upgrade-verify-{node}", spec, VERIFY_KIND)
        )
    return {"job.yaml": docs}


def default_deny_ingress() -> Manifest:
    """The namespace's default-deny ingress policy (ADR-0009).

    No caller connects into `system-upgrade`: the controller and the Plan Jobs call the API
    server, and nothing calls them. Egress stays open, because the policy declares no
    egress rule.
    """
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "default-deny-ingress", "namespace": NAMESPACE},
        "spec": {"podSelector": {}, "policyTypes": ["Ingress"]},
    }


def gated_plan(
    ctx: Context, mode: str, control_plane: Manifest, deadline: int
) -> Manifest:
    """The Plan `k3s-<mode>`, which upgrades the nodes of `system_upgrade_nodes` it selects.

    `prepare` runs the gate script from the host package, so a node without the package fails
    `prepare`, the closed direction.

    Args:
        ctx: The role's render context.
        mode: `server` or `agent`: the Plan's name and the gate script's mode.
        control_plane: The match expression on the control-plane label.
        deadline: The Plan's `jobActiveDeadlineSecs`.
    """
    prepare = {
        "image": ctx["k8s_python_image"],
        "command": ["python3"],
        "args": ["/host/usr/lib/homelab/k3s_gates.py", mode, "--host-root", "/host"],
    }
    return plan(
        ctx,
        f"k3s-{mode}",
        [control_plane, _hostnames(ctx["system_upgrade_nodes"])],
        deadline,
        {"prepare": prepare, "upgrade": {"image": UPGRADE_IMAGE}},
    )


def pi_plan(ctx: Context) -> Manifest:
    """The Plan `k3s-pi`, which upgrades daniel-pi5 behind checks of its own.

    An empty `system_upgrade_nodes` pauses it too. Its Job has no deadline and its pod tolerates
    a node that is down, so for a Pi that is off the pod waits on it and starts when it returns.
    A deadline would end the wait in a failed Job, which SUC does not run again.
    """
    script = role_file(ctx, "files/k3s_pi_upgrade.sh")

    def step(mode: str, env: list[Manifest]) -> Manifest:
        return {
            "image": UPGRADE_IMAGE,
            "command": ["sh", "-c"],
            "args": [script, "k3s_pi_upgrade.sh", mode],
            "envs": env,
        }

    node = {
        "name": "NODE_NAME",
        "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}},
    }
    digest = {"name": "K3S_SHA256", "value": ctx["k3s_binary_sha256_arm64"]}
    return plan(
        ctx,
        "k3s-pi",
        [_hostnames([PI] if ctx["system_upgrade_nodes"] else [])],
        0,
        {
            "tolerations": [
                {
                    "key": "homelab/host",
                    "operator": "Equal",
                    "value": PI,
                    "effect": "NoSchedule",
                },
                {"key": "node.kubernetes.io/not-ready", "operator": "Exists"},
                {"key": "node.kubernetes.io/unreachable", "operator": "Exists"},
            ],
            "prepare": step("prepare", [node]),
            "upgrade": step("upgrade", [digest]),
        },
    )


def _hostnames(nodes: list[str]) -> Manifest:
    """The match expression for `nodes`. An empty list names a host no node carries."""
    return {
        "key": "kubernetes.io/hostname",
        "operator": "In",
        "values": nodes or ["no-node-selected"],
    }


def plan(
    ctx: Context, name: str, select: list[Manifest], deadline: int, steps: Manifest
) -> Manifest:
    """A Plan at the k3s pin, less the nodes that carry the pause label.

    `concurrency: 1` with no cordon and no drain, because the runbook neither cordons nor
    drains and a failed Job would leave a cordoned node cordoned.

    Args:
        ctx: The role's render context.
        name: The Plan's name.
        select: The match expressions of the nodes it upgrades.
        deadline: `jobActiveDeadlineSecs`, where 0 is no deadline.
        steps: The spec's `prepare` and `upgrade`, and any `tolerations`.
    """
    paused = {"key": "homelab/k3s-upgrade-paused", "operator": "DoesNotExist"}
    return {
        "apiVersion": "upgrade.cattle.io/v1",
        "kind": "Plan",
        "metadata": {"name": name, "namespace": NAMESPACE},
        "spec": {
            "concurrency": 1,
            "version": ctx["k3s_version"],
            "serviceAccountName": ACCOUNT,
            "jobActiveDeadlineSecs": deadline,
            "nodeSelector": {"matchExpressions": [*select, paused]},
            **steps,
        },
    }


def _binding(kind: str, name: str, namespace: str | None) -> Manifest:
    """The binding of `ACCOUNT` to the `kind` called `name`, which takes the same name."""
    scope = {"namespace": namespace} if namespace else {}
    return {
        "apiVersion": f"{RBAC}/v1",
        "kind": f"{kind}Binding",
        "metadata": {"name": name, **scope},
        "roleRef": {"apiGroup": RBAC, "kind": kind, "name": name},
        "subjects": [
            {"kind": "ServiceAccount", "name": ACCOUNT, "namespace": NAMESPACE}
        ],
    }


def _read(group: str, resources: list[str], names: list[str] | None = None) -> Manifest:
    return {
        "apiGroups": [group],
        "resources": resources,
        **({"resourceNames": names} if names else {}),
        "verbs": ["get"] if names else ["get", "list"],
    }


def rbac() -> list[Manifest]:
    """The gates' identity: what the `prepare` gates read and nothing more."""
    gate, kube_system = "k3s-plan-gate", "k3s-plan-kube-system"
    return [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": ACCOUNT, "namespace": NAMESPACE},
        },
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "ClusterRole",
            "metadata": {"name": gate},
            "rules": [
                _read("", ["nodes"]),
                _read("longhorn.io", ["volumes", "backups"]),
                _read("upgrade.cattle.io", ["plans"]),
            ],
        },
        _binding("ClusterRole", gate, None),
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "Role",
            "metadata": {"name": kube_system, "namespace": "kube-system"},
            "rules": [
                _read("apps", ["deployments"], ["coredns"]),
                # The kube-controller-manager Lease changes holder when the server restarts.
                _read("coordination.k8s.io", ["leases"], ["kube-controller-manager"]),
            ],
        },
        _binding("Role", kube_system, "kube-system"),
    ]
