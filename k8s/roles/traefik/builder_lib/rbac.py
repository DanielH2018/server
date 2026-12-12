"""traefik's ServiceAccount, its cluster-scoped grants and one Role and RoleBinding per watched namespace.

Derived from the pinned upstream at
https://raw.githubusercontent.com/traefik/traefik/v3.7/docs/content/reference/dynamic-configuration/kubernetes-crd-rbac.yml
but not a verbatim copy. Re-syncing from upstream is not a copy-paste: take upstream's rule
list, then place each rule by scope using the factory layout in the DECIDED comment on
`cluster_role`.
"""

from renderer.builders.role import Context, Manifest

NAME = "traefik-ingress-controller"
# Exempt from Flux's prune: this tag prunes, and a pruned grant fails green.
NO_PRUNE = {"kustomize.toolkit.fluxcd.io/prune": "disabled"}
RBAC = "rbac.authorization.k8s.io/v1"
READ = ["get", "list", "watch"]


def cluster_role() -> Manifest:
    # DECIDED: (2026-08-24) split upstream's single ClusterRole into a cluster-scoped role holding
    # only what is genuinely cluster-scoped, plus one namespaced Role per watched namespace.
    # Upstream ships one ClusterRole because it must work for any deployment, including one
    # watching all namespaces. This deployment watches exactly three
    # (static-config `providers.kubernetesCRD.namespaces`, `allowCrossNamespace` off), so
    # the cluster-wide grant buys nothing here and costs a great deal.
    #
    # WHAT IT COST. `secrets` cluster-wide, `get/list/watch`, bound with a ClusterRoleBinding, on
    # the only internet-facing workload in the fleet. The pod does not set
    # `automountServiceAccountToken: false`, so the token is on disk in FIVE containers (traefik,
    # the crowdsec-agent and access-log-rotate sidecars, and two init containers), and code
    # execution in any of them read every Secret in the cluster in one call. The dynamic
    # Middlewares keep the CrowdSec LAPI key in a Secret because a Middleware CRD is readable by
    # the read-only kubeconfig, and this grant read that Secret directly.
    #
    # WHAT MUST NOT BE "FIXED" HERE. Do NOT set `automountServiceAccountToken: false` on the pod.
    # The kubernetesCRD provider needs that token to reach the API server at all; Traefik is a
    # REQUIRED exception to the estate-wide convention, not a violation of it.
    #
    # Do NOT simply delete the `secrets` rule either, which is the obvious-looking fix. Traefik
    # v3.7's CRD client builds a Secrets informer UNCONDITIONALLY, one per watched namespace, and
    # blocks on its cache sync before publishing any dynamic configuration — nothing in that path
    # is conditional on an IngressRoute or Middleware actually referencing a Secret. Remove the
    # grant and the LIST is Forbidden, the cache never syncs, and Traefik serves ZERO routes while
    # FAILING GREEN: the probes hit /ping from the static config, so the pod stays 1/1 Ready and
    # `probe.py health traefik` exits 0 while every hostname 404s. `resourceNames` is not an escape
    # hatch either — the authorizer applies it only to requests naming a single object, so it
    # cannot authorize an informer's LIST at all.
    #
    # WHY THIS SPLIT IS THE SAFE SHAPE, checked against the v3.7 source rather than inferred:
    # `pkg/provider/kubernetes/crd/client.go` builds exactly ONE cluster-scoped informer —
    # `clusterScopeFactory ... Core().V1().Nodes()` — and everything else per-namespace:
    # the traefik.io CRDs, then Services + EndpointSlices + ConfigMaps, then Secrets in their own
    # factory. So Nodes is the only rule that genuinely needs cluster scope.
    #
    # Blast-radius REDUCTION, not elimination: Traefik still reads every Secret in the three
    # watched namespaces, which includes `authelia-config` and Longhorn's B2 credentials. What it
    # loses is kube-system and every other namespace.
    return {
        "apiVersion": RBAC,
        "kind": "ClusterRole",
        "metadata": {"name": NAME, "labels": NO_PRUNE},
        "rules": [
            # The only genuinely cluster-scoped read: the Nodes informer, for
            # NodePort/ExternalName resolution.
            {"apiGroups": [""], "resources": ["nodes"], "verbs": READ},
            # Unused while kubernetesIngress is off; kept so enabling it does not fail on a
            # missing grant.
            {
                "apiGroups": ["extensions", "networking.k8s.io"],
                "resources": ["ingressclasses"],
                "verbs": READ,
            },
        ],
    }


def namespaced_role(namespace: str) -> Manifest:
    return {
        "apiVersion": RBAC,
        "kind": "Role",
        "metadata": {"name": NAME, "namespace": namespace, "labels": NO_PRUNE},
        "rules": [
            {
                "apiGroups": [""],
                "resources": ["services", "secrets", "configmaps"],
                "verbs": READ,
            },
            # Injects k8s.pod.uid / k8s.pod.name OTel attributes. A direct GET, not an informer.
            {"apiGroups": [""], "resources": ["pods"], "verbs": ["get"]},
            {
                "apiGroups": ["discovery.k8s.io"],
                "resources": ["endpointslices"],
                "verbs": READ,
            },
            # Unused while only kubernetesCRD is enabled; kept for the same reason as
            # ingressclasses.
            {
                "apiGroups": ["extensions", "networking.k8s.io"],
                "resources": ["ingresses"],
                "verbs": READ,
            },
            {
                "apiGroups": ["extensions", "networking.k8s.io"],
                "resources": ["ingresses/status"],
                "verbs": ["update"],
            },
            {
                "apiGroups": ["traefik.io"],
                "resources": [
                    "middlewares",
                    "middlewaretcps",
                    "ingressroutes",
                    "traefikservices",
                    "ingressroutetcps",
                    "ingressrouteudps",
                    "tlsoptions",
                    "tlsstores",
                    "serverstransports",
                    "serverstransporttcps",
                ],
                "verbs": READ,
            },
        ],
    }


def role_binding(ctx: Context, namespace: str) -> Manifest:
    return {
        "apiVersion": RBAC,
        "kind": "RoleBinding",
        "metadata": {"name": NAME, "namespace": namespace, "labels": NO_PRUNE},
        "roleRef": {
            "apiGroup": "rbac.authorization.k8s.io",
            "kind": "Role",
            "name": NAME,
        },
        "subjects": [
            {
                "kind": "ServiceAccount",
                "name": NAME,
                "namespace": ctx["k8s_namespace"],
            }
        ],
    }


def watched_rbac(ctx: Context) -> list[Manifest]:
    """The ClusterRole, then a Role and RoleBinding for each watched namespace.

    The namespaces come from `traefik_k8s_watched_namespaces`, the variable the static
    config lists as `providers.kubernetesCRD.namespaces`, so the two cannot drift: a
    namespace Traefik watches with no Role cannot sync its informers, and the failure is
    silent. `tests/services/traefik/test_traefik_watched_namespaces.py` holds the agreement.
    """
    documents = [cluster_role()]
    for namespace in ctx["traefik_k8s_watched_namespaces"]:
        documents += [namespaced_role(namespace), role_binding(ctx, namespace)]
    return documents


def service_account_and_binding(ctx: Context) -> list[Manifest]:
    return [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": NAME, "namespace": ctx["k8s_namespace"]},
        },
        {
            "apiVersion": RBAC,
            "kind": "ClusterRoleBinding",
            "metadata": {
                "name": NAME,
                # Exempt from prune like the ClusterRole: a pruned binding is a fail-green
                # outage.
                "labels": NO_PRUNE,
            },
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "ClusterRole",
                "name": NAME,
            },
            "subjects": [
                {
                    "kind": "ServiceAccount",
                    "name": NAME,
                    "namespace": ctx["k8s_namespace"],
                }
            ],
        },
    ]
