"""cluster-base's manifests: the workload tiers and the read-only identity."""

from renderer.builders.role import Context, Manifest

RBAC = "rbac.authorization.k8s.io"
READ = ["get", "list", "watch"]


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "priorityclass.yaml": priority_classes(),
        "readonly-rbac.yaml": readonly_rbac(ctx),
    }


def priority_classes() -> list[Manifest]:
    """The homelab's four workload tiers, each a PriorityClass.

    Every tier sits below system-node-critical (2000001000) and system-cluster-critical
    (2000000000), so the scheduler, the CNI and the kubelet's plumbing win every contest
    against a workload.

    Priority decides which pod the scheduler preempts when a node has no room, and the
    order the kubelet evicts in under node pressure. It throttles no CPU, reserves no memory
    and does not steer normal placement. Requests sit well below node capacity, so the tiers
    are insurance against memory pressure on daniel-box, whose limits are overcommitted.

    QoS ranks above priority at eviction. The kubelet sorts by QoS class first (BestEffort,
    Burstable, Guaranteed) and breaks ties within a class by priority. Nearly every workload
    here is Burstable, so the tiers do discriminate, but a Guaranteed tier-4 pod outlives a
    Burstable tier-1 one. Right tiers do not replace right requests.

    Every homelab workload carries one of these. A pod with no `priorityClassName` sits at
    0 with the unclassified infrastructure of kube-system, longhorn-system and
    observability, which is not "below tier 3". `homelab-best-effort` is a class for that
    reason.
    """
    # DECIDED: no `globalDefault: false` on any of these, though it is the default: the API server
    # drops the field when it is false, so the applied manifest would never match the live object.
    #
    # DECIDED: no PodDisruptionBudgets; nearly every Deployment is single-replica, where a PDB
    # blocks node drains permanently.
    tiers = [
        # `nut` runs the UPS primary: evicting it breaks the chain that powers daniel-server
        # down on a battery FSD. `wg-easy` is the way back in during resource pressure.
        (
            "homelab-critical",
            100000,
            "Tier 1 — edge, auth, DNS, WAF, registry, alerting. Evicted last.",
        ),
        # The three move as a group: home-assistant needs mosquitto, which needs zigbee2mqtt.
        ("homelab-automation", 50000, "Tier 2 — Home Assistant and the Zigbee chain."),
        (
            "homelab-standard",
            10000,
            "Tier 3 — game servers, media stack, feeds and bookmarks.",
        ),
        (
            "homelab-best-effort",
            1000,
            "Tier 4 — dashboards, utilities and batch work. Evicted first.",
        ),
    ]
    return [
        {
            "apiVersion": "scheduling.k8s.io/v1",
            "kind": "PriorityClass",
            "metadata": {"name": name},
            "value": value,
            "description": description,
        }
        for name, value, description in tiers
    ]


def _identity(name: str, namespace: str) -> list[Manifest]:
    """A ServiceAccount and its token Secret.

    The token does not expire, because an unattended caller cannot mint a replacement.
    Flux applies the Secret again after a delete, so deleting it alone only rotates the
    token.
    """
    return [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": name, "namespace": namespace},
        },
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {
                "name": f"{name}-token",
                "namespace": namespace,
                "annotations": {"kubernetes.io/service-account.name": name},
            },
            "type": "kubernetes.io/service-account-token",
        },
    ]


def _binding(
    kind: str, name: str, role: str, subject: Manifest, namespace: str | None = None
) -> Manifest:
    """A `kind`Binding `name` of `subject` to the `kind` named `role`."""
    return {
        "apiVersion": f"{RBAC}/v1",
        "kind": f"{kind}Binding",
        "metadata": {"name": name, **({"namespace": namespace} if namespace else {})},
        "roleRef": {"apiGroup": RBAC, "kind": kind, "name": role},
        "subjects": [subject],
    }


def readonly_rbac(ctx: Context) -> list[Manifest]:
    """The read-only identity every diagnostic runs as.

    It is bound to `view` and to the additive ClusterRole below, because `view` grants no
    nodes, PersistentVolumes, StorageClasses or CRDs. The admin kubeconfig is root:root
    0640, reachable only through sudo, which an unattended caller cannot use.
    """
    name = ctx["k3s_readonly_sa_name"]
    namespace = ctx["k3s_readonly_sa_namespace"]
    subject = {"kind": "ServiceAccount", "name": name, "namespace": namespace}
    lease = "homelab-readonly-kcm-lease"
    return [
        *_identity(name, namespace),
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "ClusterRole",
            "metadata": {"name": name},
            # Left out on purpose: secrets (every credential is in one), pods/exec and
            # pods/portforward (code execution, not a read), and rbac.* (reading bindings
            # maps escalation paths).
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["nodes", "persistentvolumes"],
                    "verbs": READ,
                },
                {
                    "apiGroups": ["storage.k8s.io"],
                    "resources": ["storageclasses", "volumeattachments"],
                    "verbs": READ,
                },
                {
                    "apiGroups": ["apiextensions.k8s.io"],
                    "resources": ["customresourcedefinitions"],
                    "verbs": READ,
                },
                *(
                    {"apiGroups": [group], "resources": ["*"], "verbs": READ}
                    for group in ctx["k3s_readonly_crd_api_groups"]
                ),
            ],
        },
        _binding("ClusterRole", f"{name}-view", "view", subject),
        _binding("ClusterRole", name, name, subject),
        # One Lease read for the server-restart guard (`kube-controller-manager`'s
        # acquireTime). `view` grants no Lease, and `resourceNames` keeps a list Forbidden.
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "Role",
            "metadata": {"name": lease, "namespace": "kube-system"},
            "rules": [
                {
                    "apiGroups": ["coordination.k8s.io"],
                    "resources": ["leases"],
                    "resourceNames": ["kube-controller-manager"],
                    "verbs": ["get"],
                }
            ],
        },
        _binding("Role", lease, lease, subject, namespace="kube-system"),
    ]
