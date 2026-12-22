"""coredns's manifests: the Corefile ConfigMap, the `kube-dns` Service, the RBAC and the Deployment.

They derive from k3s's `manifests/coredns.yaml` at `k3s_version` (v1.37.2+k3s1), read through
`gh api` on 2026-10-11, with `%{SYSTEM_DEFAULT_REGISTRY}%` written as the empty string.
Everything is upstream's except what the fleet guards force. Each difference below reaches the
cluster at the promote, and the pod-template ones roll the replicas:

- `replicas` is `2` where upstream sets none, which means one. The hostname spread constraint
  places the second replica on the other node, so a roll or a daniel-box reboot leaves one
  resolver serving. It is a spec field, so nothing rolls for it.
- `spec_shell` writes `revisionHistoryLimit: 3` over upstream's `0`. It is a spec field, so
  nothing rolls for it.
- `pod_shell` writes `enableServiceLinks: false`, which upstream lacks.
- `pod_shell` writes the pod-level `runAsNonRoot: true` and `runAsUser: 65532`. The pinned
  image declares `USER 65532:65532` (read from the registry's image config for
  rancher/mirrored-coredns-coredns:1.14.7 on 2026-10-22), so the pod already runs as that
  uid. The pin asserts what the image does and refuses a tag whose USER moves.
- `container_resources` adds `limits.cpu: "1"`, which upstream lacks. Memory and both
  requests are upstream's. test_namespace_resource_defaults.py requires every container to
  set all four quantities, and CoreDNS measured 3m CPU on 2026-10-22, so 1 core cannot
  throttle it.
- `hardened_security_context` writes `drop: [ALL]` where upstream writes `drop: [all]`. The
  runtime reads both as the same capability set. The block keeps upstream's
  `NET_BIND_SERVICE` add-back, which binding port 53 needs.
- The image is `coredns_image`, upstream's line plus the tag's digest, which the test in
  hosts/tests/k3s/test_coredns_image_follows_bundled_manifest.py holds.
"""

from renderer.builders import workload
from renderer.builders.payload import public_payload
from renderer.builders.role import Context, Manifest

NAMESPACE = "kube-system"
SELECTOR = {"k8s-app": "kube-dns"}
NO_RESTART = {
    "coredns": "the Corefile's reload plugin re-reads the ConfigMap, and every pod resolves "
    "through it",
}


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "configmap.yaml": [configmap(ctx)],
        "service.yaml": [service(ctx)],
        "rbac.yaml": rbac(),
        "deployment.yaml": [deployment(ctx)],
    }


def configmap(ctx: Context) -> Manifest:
    """The Corefile key of kube-system/coredns, and nothing else.

    k3s's node controller writes `NodeHosts` into this ConfigMap and keeps writing it, so Flux
    never declares the key. Under server-side apply a key the render omits stays with its
    writer. Declaring `NodeHosts` here would fight the controller, and applying a ConfigMap
    with an empty one would blank the node names no pod could then resolve until the next
    node event. k8s/roles/coredns/tests/test_coredns_render.py holds the one-key rule.
    """
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "coredns", "namespace": NAMESPACE},
        "data": {"Corefile": public_payload(ctx, "config/coredns-corefile.j2")},
    }


def service(ctx: Context) -> Manifest:
    """The `kube-dns` Service, at the cluster IP the cluster already holds (`clusterIP` is immutable)."""
    cluster_ip = ctx["coredns_cluster_ip"]
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {
            "name": "kube-dns",
            "namespace": NAMESPACE,
            "annotations": {
                "prometheus.io/port": "9153",
                "prometheus.io/scrape": "true",
            },
            "labels": {
                "k8s-app": "kube-dns",
                "kubernetes.io/cluster-service": "true",
                "kubernetes.io/name": "CoreDNS",
            },
        },
        "spec": {
            "selector": dict(SELECTOR),
            "clusterIP": cluster_ip,
            "clusterIPs": [cluster_ip],
            "ports": [
                {"name": "dns", "port": 53, "protocol": "UDP"},
                {"name": "dns-tcp", "port": 53, "protocol": "TCP"},
                {"name": "metrics", "port": 9153, "protocol": "TCP"},
            ],
            "ipFamilyPolicy": "SingleStack",
        },
    }


def rbac() -> list[Manifest]:
    """k3s's CoreDNS ServiceAccount, ClusterRole and ClusterRoleBinding, as the manifest ships them."""
    bootstrapping = {"kubernetes.io/bootstrapping": "rbac-defaults"}
    return [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": "coredns", "namespace": NAMESPACE},
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRole",
            "metadata": {"labels": bootstrapping, "name": "system:coredns"},
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["endpoints", "services", "pods", "namespaces"],
                    "verbs": ["list", "watch"],
                },
                {
                    "apiGroups": ["discovery.k8s.io"],
                    "resources": ["endpointslices"],
                    "verbs": ["list", "watch"],
                },
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRoleBinding",
            "metadata": {
                "annotations": {"rbac.authorization.kubernetes.io/autoupdate": "true"},
                "labels": bootstrapping,
                "name": "system:coredns",
            },
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "ClusterRole",
                "name": "system:coredns",
            },
            "subjects": [
                {"kind": "ServiceAccount", "name": "coredns", "namespace": NAMESPACE}
            ],
        },
    ]


def spread(topology_key: str, when_unsatisfiable: str) -> Manifest:
    """A topology spread constraint over the CoreDNS pods."""
    return {
        "maxSkew": 1,
        "topologyKey": topology_key,
        "whenUnsatisfiable": when_unsatisfiable,
        "labelSelector": {"matchLabels": dict(SELECTOR)},
    }


def deployment(ctx: Context) -> Manifest:
    container = {
        "name": "coredns",
        "image": ctx["coredns_image"],
        "imagePullPolicy": "IfNotPresent",
        "resources": workload.container_resources(
            cpu_limit="1", mem_limit="170Mi", cpu_request="100m", mem_request="70Mi"
        ),
        "args": ["-conf", "/etc/coredns/Corefile"],
        "volumeMounts": [
            {"name": "config-volume", "mountPath": "/etc/coredns", "readOnly": True},
            {
                "name": "custom-config-volume",
                "mountPath": "/etc/coredns/custom",
                "readOnly": True,
            },
        ],
        "ports": [
            {"containerPort": 53, "name": "dns", "protocol": "UDP"},
            {"containerPort": 53, "name": "dns-tcp", "protocol": "TCP"},
            {"containerPort": 9153, "name": "metrics", "protocol": "TCP"},
        ],
        # `drop: [ALL]` plus NET_BIND_SERVICE is what binding port 53 as a non-root uid needs.
        "securityContext": workload.hardened_security_context(add=["NET_BIND_SERVICE"]),
        "livenessProbe": {
            "httpGet": {"path": "/health", "port": 8080, "scheme": "HTTP"},
            "initialDelaySeconds": 60,
            "periodSeconds": 10,
            "timeoutSeconds": 1,
            "successThreshold": 1,
            "failureThreshold": 3,
        },
        "readinessProbe": {
            "httpGet": {"path": "/ready", "port": 8181, "scheme": "HTTP"},
            "initialDelaySeconds": 0,
            "periodSeconds": 2,
            "timeoutSeconds": 1,
            "successThreshold": 1,
            "failureThreshold": 3,
        },
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "coredns",
            "namespace": NAMESPACE,
            "labels": {**SELECTOR, "kubernetes.io/name": "CoreDNS"},
        },
        "spec": {
            **workload.spec_shell("RollingUpdate", max_unavailable=1),
            "replicas": 2,
            "selector": {"matchLabels": dict(SELECTOR)},
            "template": {
                "metadata": {"labels": dict(SELECTOR)},
                "spec": {
                    # DECIDED: `system-cluster-critical`, a system class, not a homelab tier. k3s ships it so,
                    # and every tier and Flux's own controllers resolve names through this pod, so it outranks
                    # every homelab class. The entry is untiered on purpose, because `tier: platform` would
                    # derive `homelab-critical` and lower it. tests/k8s/workloads/test_pod_template_hygiene.py
                    # lists it in `_SYSTEM_TIER` with this reason.
                    **workload.pod_shell(
                        "system-cluster-critical",
                        service_account="coredns",
                        run_as_user=65532,
                        non_root=True,
                    ),
                    "tolerations": [
                        {"key": "CriticalAddonsOnly", "operator": "Exists"},
                        {
                            "key": "node-role.kubernetes.io/control-plane",
                            "operator": "Exists",
                            "effect": "NoSchedule",
                        },
                    ],
                    "nodeSelector": {"kubernetes.io/os": "linux"},
                    "topologySpreadConstraints": [
                        spread("kubernetes.io/hostname", "DoNotSchedule"),
                        spread("topology.kubernetes.io/zone", "ScheduleAnyway"),
                    ],
                    "containers": [container],
                    "dnsPolicy": "Default",
                    "volumes": [
                        {
                            "name": "config-volume",
                            "configMap": {
                                "name": "coredns",
                                "items": [
                                    {"key": "Corefile", "path": "Corefile"},
                                    {"key": "NodeHosts", "path": "NodeHosts"},
                                ],
                            },
                        },
                        {
                            "name": "custom-config-volume",
                            "configMap": {"name": "coredns-custom", "optional": True},
                        },
                    ],
                },
            },
        },
    }
