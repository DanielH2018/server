"""homelab-mcp's manifests: its Deployment, its code, its read-only cluster identity and Service."""

from renderer.builders import edge, workload
from renderer.builders.payload import repo_file, role_file
from renderer.builders.role import Context, Manifest

# DECIDED: keep this server although sessions on daniel-box use probe.py and kubectl instead
# (operator ruling, 2026-12-22). Claude on the operator's desktop is registered with it.
NAME = "homelab-mcp"
SECRET = "homelab-mcp-secrets"
SCRIPT = "homelab-mcp-script"
SOURCE_ROOT = "/srv/homelab-src"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "rbac.yaml": rbac(ctx),
        "script-configmap.yaml": [script_configmap(ctx)],
        "service.yaml": [edge.default_service(ctx)],
    }


def _secret_env(key: str) -> Manifest:
    return {"name": key, "valueFrom": {"secretKeyRef": {"name": SECRET, "key": key}}}


def script_configmap(ctx: Context) -> Manifest:
    """The server's modules, which the pod mounts at /app over an image of packages alone.

    Each file is read as it is: app.py embeds PromQL whose {{...}} braces Jinja would eat.
    """
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": SCRIPT, "namespace": ctx["k8s_namespace"]},
        "data": {
            "app.py": role_file(ctx, "files/app.py"),
            "safe_reads.py": role_file(ctx, "files/safe_reads.py"),
            "k8s_reads.py": role_file(ctx, "files/k8s_reads.py"),
            "refusing_server.py": role_file(ctx, "files/refusing_server.py"),
            # Outside this role: an edit rolls this pod too.
            "obs_api.py": repo_file(ctx, "scripts/lib/obs_api.py"),
        },
    }


def deployment(ctx: Context) -> Manifest:
    namespace, domain = ctx["k8s_namespace"], ctx["domain"]
    port = ctx["container_item"]["port"]
    source_dirs = ctx["homelab_mcp_source_dirs"]
    # Every backend this server reads is cluster-hosted.
    env = {
        "PROMETHEUS_URL": "http://prometheus.observability.svc.cluster.local:9090",
        "LOKI_URL": f"http://loki-homelab.{namespace}.svc.cluster.local:3100",
        # Only claude_code_events reads it, through the metadata whitelist; the raw store
        # has no LAN route.
        "CLAUDE_LOKI_URL": (
            f"http://loki.{ctx['k8s_observability_namespace']}.svc.cluster.local:3100"
        ),
        "HA_URL": f"http://home-assistant.{namespace}.svc.cluster.local:8123",
        "HOMELAB_FILE_ROOT": SOURCE_ROOT,
        # Trusted host for the MCP transport's DNS-rebinding guard (else 421).
        "MCP_PUBLIC_HOST": f"mcp.local.{domain}",
        "PORT": str(port),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TZ": ctx["tz"],
    }
    container = {
        "name": NAME,
        "image": workload.built_image(ctx, "homelab-mcp"),
        "imagePullPolicy": "IfNotPresent",
        "command": ["python", "/app/app.py"],
        "ports": [{"containerPort": port}],
        "securityContext": workload.hardened_security_context(),
        "env": [
            _secret_env("HOMELAB_MCP_TOKEN"),
            _secret_env("HOMELAB_HA_TOKEN"),
            *({"name": name, "value": value} for name, value in env.items()),
        ],
        "volumeMounts": [
            {"name": SCRIPT, "mountPath": "/app", "readOnly": True},
            # secrets/ is not mounted and secret names are denied in-app
            # (safe_reads.path_is_denied).
            *(
                {
                    "name": f"homelab-mcp-src-{directory}",
                    "mountPath": f"{SOURCE_ROOT}/{directory}",
                    "readOnly": True,
                }
                for directory in source_dirs
            ),
            {"name": "homelab-mcp-tmp", "mountPath": "/tmp"},
        ],
        "readinessProbe": {
            "tcpSocket": {"port": port},
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "tcpSocket": {"port": port},
            "initialDelaySeconds": 20,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["homelab_mcp_k8s_cpu_limit"],
            mem_limit=ctx["homelab_mcp_k8s_mem_limit"],
            cpu_request=ctx["homelab_mcp_k8s_cpu_request"],
            mem_request=ctx["homelab_mcp_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": NAME, "namespace": namespace},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {"labels": {"app": NAME, "netpol-baseline": "enforced"}},
                "spec": {
                    # The pod's cluster identity (`rbac`) is the exact surface of the
                    # cluster-API tools.
                    **workload.pod_shell(
                        "homelab-best-effort",
                        service_account=NAME,
                        run_as_user=1000,
                        run_as_group=1000,
                        non_root=True,
                    ),
                    # Pinned: the source mounts read the node's checkout, and only the
                    # primary node's has the checkout-sync timer.
                    **workload.node_affinity_required(ctx["k8s_primary_node"]),
                    "containers": [container],
                    "volumes": [
                        {"name": SCRIPT, "configMap": {"name": SCRIPT}},
                        # hostPath because the pinned node already holds a synced checkout.
                        *(
                            {
                                "name": f"homelab-mcp-src-{directory}",
                                "hostPath": {
                                    "path": f"/home/{ctx['sys_user']}/server/{directory}",
                                    "type": "Directory",
                                },
                            }
                            for directory in source_dirs
                        ),
                        {"name": "homelab-mcp-tmp", "emptyDir": {}},
                    ],
                },
            },
        },
    }


def rbac(ctx: Context) -> list[Manifest]:
    """The pod's own read-only cluster identity.

    It is narrower than the shell's `homelab-readonly` account: no watch, no secrets and no
    exec. It grants get and list on the workload shapes plus `pods/log`, which is exactly
    the tool surface (`list_pods`, `workload_status`, `list_nodes`, `pod_logs`).
    """
    account = {"name": NAME, "namespace": ctx["k8s_namespace"]}
    grant = "homelab-mcp-read"
    return [
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": account},
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRole",
            "metadata": {"name": grant},
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["pods", "pods/log", "nodes"],
                    "verbs": ["get", "list"],
                },
                {
                    "apiGroups": ["apps"],
                    "resources": ["deployments", "daemonsets"],
                    "verbs": ["get", "list"],
                },
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRoleBinding",
            "metadata": {"name": grant},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "ClusterRole",
                "name": grant,
            },
            "subjects": [{"kind": "ServiceAccount", **account}],
        },
    ]
