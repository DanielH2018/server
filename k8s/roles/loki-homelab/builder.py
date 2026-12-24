"""loki-homelab's manifests: Loki, its config and rules, its two LAN doors and the Alloy shipper."""

from renderer.builders import edge, workload
from renderer.builders.payload import payload, role_file
from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "alloy-daemonset.yaml": alloy(ctx),
        "configmap.yaml": [configmap(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "ingressroute-push.yaml": [push_route(ctx)],
        "ingressroute.yaml": [read_route(ctx)],
        "rules-configmap.yaml": [rules_configmap(ctx)],
        "service.yaml": [edge.default_service(ctx)],
    }


def configmap(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "loki-homelab-config", "namespace": ctx["k8s_namespace"]},
        "data": {
            "loki.yaml": payload(ctx, "config/loki.yaml.j2"),
            "config.alloy": payload(ctx, "config/config.alloy.j2"),
        },
    }


def rules_configmap(ctx: Context) -> Manifest:
    """The ruler's tenant directory: one key per group in `loki_homelab_rule_groups`.

    The list names each file because the render has no glob, so a file it omits never
    reaches the ruler. `scripts/validate/alert_rules.py` fails when the files, the list and
    these keys disagree.
    """
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "loki-homelab-rules", "namespace": ctx["k8s_namespace"]},
        "data": {
            f"{group}.yaml": role_file(ctx, f"files/rules/{group}.yaml") + "\n"
            for group in ctx["loki_homelab_rule_groups"]
        },
    }


def read_route(ctx: Context) -> Manifest:
    """The door `probe.py` reads through from either node. In-cluster callers use the ClusterIP.

    A LogQL client cannot follow an Authelia redirect, so the ClientIP guard is the gate.
    """
    # DECIDED 2026-08-24: was PathPrefix(`/`) with extra_client_cidrs=['10.42.0.0/16'].
    # Those two gave every pod the whole API of an `auth_enabled: false` Loki: its config,
    # every log line, push and delete. A NetworkPolicy cannot contain it, because a request
    # through this route carries Traefik's identity, not the sender's. probe.py runs on a
    # host and reads only labels, query and query_range under /loki/api/v1/, hence the prefix.
    #
    # The sources are the nodes' cni0 gateways and flannel.1 addresses. A host process
    # arrives as its node's cni0 gateway when Traefik's pod is on that node, and as its
    # flannel.1 address when it is on the other, so both lists are needed:
    # tests/k8s/edge/test_loki_read_route_admits_probe_py.py. Neither list is
    # netpol_baseline_node_cidrs, which 16 workloads read: widening that must not widen
    # this route.
    #
    # Residual, accepted: the prefix still holds push and delete, because PathPrefix cannot
    # exclude. They are reachable from the two nodes only.
    return edge.monitoring_route(
        ctx,
        "/loki/api/v1/",
        [*ctx["k3s_cni0_gateways"], *ctx["k3s_flannel_node_ips"]],
    )


def push_route(ctx: Context) -> Manifest:
    """daniel-pi's push-only door, a router of its own so the Pi gets no query and no delete.

    Push is a write to a store with no login, trusted by source address. Replace the trust
    with a credential if Loki gains auth.
    """
    return edge.monitoring_route(
        ctx, "/loki/api/v1/push", [f"{ctx['k8s_pi_client_ip']}/32"], door="-push"
    )


def deployment(ctx: Context) -> Manifest:
    ready = {"path": "/ready", "port": 3100}
    mem_limit_mib = ctx["loki_homelab_mem_limit_mib"]
    container = {
        "name": "loki",
        "image": ctx["k8s_loki_image"],
        "imagePullPolicy": "IfNotPresent",
        "args": ["-config.file=/etc/loki/loki.yaml"],
        "securityContext": workload.hardened_security_context(non_root=True),
        "env": [workload.go_heap_cap(mem_limit_mib)],
        "ports": [{"name": "http", "containerPort": 3100}],
        "volumeMounts": [
            {"name": "loki-homelab-config", "mountPath": "/etc/loki"},
            {"name": "loki-homelab-data", "mountPath": "/loki"},
            # Outside /etc/loki, so the config volume's atomic swap never touches it.
            {
                "name": "loki-homelab-rules",
                "mountPath": "/etc/loki-rules/fake",
                "readOnly": True,
            },
            {"name": "loki-homelab-tmp", "mountPath": "/tmp"},
        ],
        "readinessProbe": {
            "httpGet": ready,
            "initialDelaySeconds": 10,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": ready,
            "initialDelaySeconds": 60,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["loki_homelab_cpu_limit"],
            mem_limit=f"{mem_limit_mib}Mi",
            cpu_request=ctx["loki_homelab_cpu_request"],
            mem_request=ctx["loki_homelab_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "loki-homelab", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # An RWO claim: a rolling update deadlocks on the volume.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "loki-homelab"}},
            "template": {
                "metadata": {
                    "labels": {"app": "loki-homelab", "netpol-baseline": "enforced"}
                },
                "spec": {
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=10001,
                        run_as_group=10001,
                        fs_group=10001,
                    ),
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "loki-homelab-config",
                            "configMap": {
                                "name": "loki-homelab-config",
                                "items": [{"key": "loki.yaml", "path": "loki.yaml"}],
                            },
                        },
                        {
                            "name": "loki-homelab-rules",
                            "configMap": {"name": "loki-homelab-rules"},
                        },
                        {
                            "name": "loki-homelab-data",
                            "persistentVolumeClaim": {
                                "claimName": ctx["loki_homelab_claim"]
                            },
                        },
                        {"name": "loki-homelab-tmp", "emptyDir": {}},
                    ],
                },
            },
        },
    }


def alloy(ctx: Context) -> list[Manifest]:
    """The Alloy DaemonSet and the identity it lists pods with."""
    namespace = ctx["k8s_namespace"]
    # The apiserver's audit log is on daniel-box alone. DirectoryOrCreate, not Directory:
    # daniel-server has no such directory, and Directory would stick its pod in
    # ContainerCreating.
    audit_dir = ctx["k3s_audit_log_dir"] if ctx.get("k3s_audit_log_enabled") else None
    ready = {"path": "/-/ready", "port": "http-metrics"}
    container = {
        "name": "alloy",
        "image": ctx["loki_homelab_k8s_alloy_image"],
        "imagePullPolicy": "IfNotPresent",
        "args": [
            "run",
            "/etc/alloy/config.alloy",
            # Alloy binds 127.0.0.1 by default; the probes and the scrape need the pod IP.
            "--server.http.listen-addr=0.0.0.0:12345",
            # The tailing cursor, on the positions volume.
            "--storage.path=/var/lib/alloy/data",
            # Pi-hole blocks stats.grafana.org, so each report would spend its retries on
            # a name that never resolves.
            "--disable-reporting",
        ],
        "env": [
            # A pod's own HOSTNAME is the pod name, which changes on restart and matches
            # no node in the selector.
            {
                "name": "HOSTNAME",
                "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}},
            }
        ],
        "ports": [{"name": "http-metrics", "containerPort": 12345}],
        "readinessProbe": {
            "httpGet": ready,
            "initialDelaySeconds": 10,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": ready,
            "initialDelaySeconds": 60,
            "periodSeconds": 30,
            "failureThreshold": 10,
        },
        # Root, written out in full: syslog and auth.log are 640 and syslog-owned, so root
        # with ALL dropped needs DAC_READ_SEARCH to read them.
        "securityContext": {
            "runAsUser": 0,
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"], "add": ["DAC_READ_SEARCH"]},
        },
        "volumeMounts": [
            {"name": "alloy-config", "mountPath": "/etc/alloy"},
            {"name": "alloy-varlog", "mountPath": "/var/log", "readOnly": True},
            {"name": "alloy-positions", "mountPath": "/var/lib/alloy/data"},
            {"name": "alloy-tmp", "mountPath": "/tmp"},
            *(
                [{"name": "k8s-audit", "mountPath": audit_dir, "readOnly": True}]
                if audit_dir
                else []
            ),
        ],
        "resources": workload.container_resources(
            cpu_limit="1", mem_limit="384Mi", cpu_request="50m", mem_request="128Mi"
        ),
    }
    return [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": "alloy", "namespace": namespace},
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRole",
            "metadata": {"name": "alloy"},
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["pods"],
                    "verbs": ["get", "list", "watch"],
                }
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRoleBinding",
            "metadata": {"name": "alloy"},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "ClusterRole",
                "name": "alloy",
            },
            "subjects": [
                {"kind": "ServiceAccount", "name": "alloy", "namespace": namespace}
            ],
        },
        {
            "apiVersion": "apps/v1",
            "kind": "DaemonSet",
            "metadata": {"name": "alloy", "namespace": namespace},
            "spec": {
                "selector": {"matchLabels": {"app": "alloy"}},
                "template": {
                    "metadata": {
                        # netpol-baseline's loki-homelab policy and the observability
                        # Prometheus job match `app: alloy`.
                        "labels": {"app": "alloy", "netpol-baseline": "enforced"}
                    },
                    "spec": {
                        **workload.pod_shell(
                            "homelab-best-effort", service_account="alloy"
                        ),
                        "containers": [container],
                        "volumes": [
                            {
                                "name": "alloy-config",
                                "configMap": {
                                    "name": "loki-homelab-config",
                                    "items": [
                                        {"key": "config.alloy", "path": "config.alloy"}
                                    ],
                                },
                            },
                            {"name": "alloy-varlog", "hostPath": {"path": "/var/log"}},
                            {
                                "name": "alloy-positions",
                                # A directory of its own: Alloy cannot read Promtail's
                                # positions.yaml.
                                "hostPath": {
                                    "path": "/var/lib/alloy-positions",
                                    "type": "DirectoryOrCreate",
                                },
                            },
                            *(
                                [
                                    {
                                        "name": "k8s-audit",
                                        "hostPath": {
                                            "path": audit_dir,
                                            "type": "DirectoryOrCreate",
                                        },
                                    }
                                ]
                                if audit_dir
                                else []
                            ),
                            {"name": "alloy-tmp", "emptyDir": {}},
                        ],
                    },
                },
            },
        },
    ]
