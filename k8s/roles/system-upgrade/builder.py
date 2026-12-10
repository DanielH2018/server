"""system-upgrade's manifests: the two k3s Plans, the gates' identity and the namespace fence.

The controller and the Plan CRD are vendored files under `files/upstream/`, which the
renderer attaches to the tag as they are.
"""

from renderer.builders.role import Context, Manifest

NAMESPACE = "system-upgrade"
# Both Plans name this account in `serviceAccountName`, because SUC's own `system-upgrade`
# account cannot read Longhorn. SUC hashes `serviceAccountName` into the Plan's `latestHash`,
# so a change of this name re-runs the Jobs on every selected node. The Role's name and
# rules are not hashed.
ACCOUNT = "k3s-plan"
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
            plan(ctx, "agent", agent, ctx["system_upgrade_agent_deadline_secs"])
        ],
        "plan-k3s-server.yaml": [
            plan(ctx, "server", server, ctx["system_upgrade_server_deadline_secs"])
        ],
        "rbac.yaml": rbac(),
    }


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


def plan(ctx: Context, mode: str, control_plane: Manifest, deadline: int) -> Manifest:
    """The Plan `k3s-<mode>`, which upgrades the nodes of `system_upgrade_nodes` it selects.

    An empty list selects `no-node-selected`, a hostname no node carries. `concurrency: 1`
    with no cordon and no drain, because the runbook neither cordons nor drains and a failed
    Job would leave a cordoned node cordoned. `prepare` runs the gate script from the host
    package, so a node without the package fails `prepare`, the closed direction.

    Args:
        ctx: The role's render context.
        mode: `server` or `agent`: the Plan's name and the gate script's mode.
        control_plane: The match expression on the control-plane label.
        deadline: The Plan's `jobActiveDeadlineSecs`.
    """
    return {
        "apiVersion": "upgrade.cattle.io/v1",
        "kind": "Plan",
        "metadata": {"name": f"k3s-{mode}", "namespace": NAMESPACE},
        "spec": {
            "concurrency": 1,
            "version": ctx["k3s_version"],
            "serviceAccountName": ACCOUNT,
            "jobActiveDeadlineSecs": deadline,
            "nodeSelector": {
                "matchExpressions": [
                    control_plane,
                    {
                        "key": "kubernetes.io/hostname",
                        "operator": "In",
                        "values": ctx["system_upgrade_nodes"] or ["no-node-selected"],
                    },
                    {"key": "homelab/k3s-upgrade-paused", "operator": "DoesNotExist"},
                ]
            },
            "prepare": {
                "image": ctx["system_upgrade_gate_image"],
                "command": ["python3"],
                "args": [
                    "/host/usr/lib/homelab/k3s_gates.py",
                    mode,
                    "--host-root",
                    "/host",
                ],
            },
            "upgrade": {"image": "rancher/k3s-upgrade"},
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
