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
    # Factory layout of Traefik's CRD client: one cluster-scoped informer, for Nodes. The
    # traefik.io CRDs, Services, EndpointSlices, ConfigMaps and Secrets are read per namespace.
    # DECIDED: (2026-08-24) split upstream's single ClusterRole into a cluster-scoped role holding
    # only what is genuinely cluster-scoped, plus one namespaced Role per watched namespace,
    # because a cluster-wide `secrets` grant lets this internet-facing pod read every Secret.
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
            # Never drop `secrets`: Traefik lists them whether or not a route names one, and with
            # the LIST refused it serves zero routes while the pod reads Ready. `resourceNames`
            # cannot authorize a LIST.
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
