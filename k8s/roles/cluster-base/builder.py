"""cluster-base's manifests: the workload tiers, and the read-only and dry-run identities."""

from renderer.builders.role import Context, Manifest

RBAC = "rbac.authorization.k8s.io"
READ = ["get", "list", "watch"]


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "dryrun-rbac.yaml": dryrun_rbac(ctx),
        "priorityclass.yaml": priority_classes(),
        "readonly-rbac.yaml": readonly_rbac(ctx),
        "skip-probe-configmap.yaml": [skip_probe(ctx)],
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
    # DECIDED: no `globalDefault: false` on any of these, though it read that way until
    # 2026-08-27. It is the default, so stating it changes nothing about scheduling — and
    # stating it made every `kubectl apply` of this file report "configured" forever. The
    # API server drops globalDefault when it is false (an omitempty zero value), so the
    # field is present in the manifest and in kubectl's last-applied annotation but absent
    # from the live object. The three-way merge therefore finds a patch to make on every
    # single run, and never converges.
    #
    # ENFORCED by tests/k8s/workloads/test_priorityclass_omits_defaulted_fields.py.
    #
    # DECIDED: no PodDisruptionBudgets; every Deployment is single-replica, so a PDB blocks
    # node drains permanently.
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
        # tdarr belongs here by design: a killed transcode reruns.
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
    name = ctx["cluster_base_readonly_sa_name"]
    namespace = ctx["cluster_base_readonly_sa_namespace"]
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


def dryrun_rbac(ctx: Context) -> list[Manifest]:
    """The pre-merge dry-run identity, and the admission policy that holds it to dry runs.

    `scripts/validate/cluster_dry_run.py` applies a stub render as this ServiceAccount with
    `--dry-run=server`, so the `claude` agent user, which holds no age key, checks a branch
    against the API server before it merges.

    RBAC grants `create` and `patch` on the resources the render emits, because a
    server-side apply is a PATCH that creates a missing object. The policy matches every
    request the ServiceAccount makes and denies each whose `request.dryRun` is false. RBAC
    grants no `get`, `list`, `delete`, subresource, Secret or RBAC object. A server-side dry
    run returns the merged live object, so a Secret would come back with its live keys, and
    the policy refuses Secrets even in a dry run.

    To retire the identity, revert its objects here, then delete the live ones
    (**operator-only**: cluster-base never prunes).
    """
    name = ctx["cluster_base_dryrun_sa_name"]
    namespace = ctx["cluster_base_dryrun_sa_namespace"]
    admission = "admissionregistration.k8s.io"
    return [
        *_identity(name, namespace),
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "ClusterRole",
            "metadata": {"name": name},
            "rules": [
                *(
                    {
                        "apiGroups": [group],
                        "resources": resources,
                        "verbs": ["create", "patch"],
                    }
                    for group, resources in sorted(
                        ctx["cluster_base_dryrun_resources"].items()
                    )
                ),
                # DECIDED: the identity may `create` a ValidatingAdmissionPolicy, and nothing
                # more on admissionregistration (operator ruling on #11393, 2026-12-04).
                # `cluster_dry_run.py` sends each policy with `kubectl create
                # --dry-run=server`, so the API server compiles its CEL before a merge. The
                # policy below does not guard this grant: the API server exempts writes to
                # admission policies and bindings from every API-defined policy
                # (`isExcludedFromAPIHooks` in k8s.io/apiserver `policy/generic/plugin.go`),
                # so a create without `--dry-run` succeeds. The grant stays safe because a
                # policy enforces nothing without a binding, the identity can create, change
                # or delete no binding, and a create cannot change or remove a live policy.
                # The residual risk: a created policy stays live until the operator deletes
                # it, and one created under the name of a binding whose policy is gone, or
                # of a policy a later render adds, takes effect. The
                # `every-admission-binding-names-a-rendered-policy` row of
                # tests/k8s/rendered_properties/_security_property_rows.py fails a render
                # with a binding whose policy it does not render, which closes the first
                # case at its only source.
                {
                    "apiGroups": [admission],
                    "resources": ["validatingadmissionpolicies"],
                    "verbs": ["create"],
                },
            ],
        },
        _binding(
            "ClusterRole",
            name,
            name,
            {"kind": "ServiceAccount", "name": name, "namespace": namespace},
        ),
        {
            "apiVersion": f"{admission}/v1",
            "kind": "ValidatingAdmissionPolicy",
            "metadata": {"name": name},
            "spec": {
                # An evaluation error is a refusal.
                "failurePolicy": "Fail",
                "matchConstraints": {
                    "resourceRules": [
                        {
                            "apiGroups": ["*"],
                            "apiVersions": ["*"],
                            "resources": ["*/*"],
                            "operations": ["*"],
                        }
                    ]
                },
                "matchConditions": [
                    {
                        "name": "dryrun-service-account",
                        "expression": "request.userInfo.username == "
                        f"'system:serviceaccount:{namespace}:{name}'",
                    }
                ],
                "validations": [
                    {
                        "expression": "request.dryRun == true",
                        "message": "the dry-run identity makes dry-run requests only",
                    },
                    {
                        "expression": "!(request.resource.group == '' && "
                        "request.resource.resource == 'secrets')",
                        "message": "the dry-run identity never touches a Secret: a dry "
                        "run returns its live keys",
                    },
                ],
            },
        },
        {
            "apiVersion": f"{admission}/v1",
            "kind": "ValidatingAdmissionPolicyBinding",
            "metadata": {"name": name},
            "spec": {"policyName": name, "validationActions": ["Deny"]},
        },
    ]


def skip_probe(ctx: Context) -> Manifest:
    """An inert ConfigMap that proves the break-glass annotation. Nothing reads it.

    The break-glass procedures of docs/recovery/break-glass.md rely on
    `kustomize.toolkit.fluxcd.io/reconcile=disabled` making kustomize-controller skip an
    object while the operator edits it by hand. The operator annotates this object, edits
    `data.value`, and reads the value surviving the next two reconciles. Removing the
    annotation then shows Flux restoring `data.value` to the value below.
    """
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": ctx["cluster_base_skip_probe_name"],
            "namespace": ctx["cluster_base_readonly_sa_namespace"],
        },
        "data": {"value": "declared-in-git"},
    }
