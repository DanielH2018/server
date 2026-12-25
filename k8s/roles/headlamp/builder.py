"""headlamp's manifests. With OIDC off, whatever reaches port 4466 acts as the ServiceAccount."""

from renderer.builders import edge, workload
from renderer.builders.payload import role_scripts
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest8 import digest8
from renderer.renderer_lib.digest_job import digest_job, verify_sa
from renderer.template_filters.homepage_tiles import netpol_callers

NAME = "headlamp"
READ = ["get", "list", "watch"]
RBAC = "rbac.authorization.k8s.io"

CONFIG = "headlamp-config"
TMP = "headlamp-tmp"
PLUGINS = "headlamp-plugins"


def fetch_plugin(plugin: Manifest) -> str:
    name, version, sha256 = plugin["name"], plugin["version"], plugin["sha256"]
    asset_prefix = plugin.get("asset_prefix", "")
    return f"""\
wget -q -O {name}.tgz "https://github.com/headlamp-k8s/plugins/releases/download/{name}-{version}/{asset_prefix}{name}-{version}.tar.gz"
echo "{sha256}  {name}.tgz" | sha256sum -c -
tar xzf {name}.tgz -C /headlamp/plugins
echo "installed plugin {name} {version}"
"""


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    entry = ctx["container_item"]
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        # Traefik alone: any other caller would skip Authelia, which runs on the IngressRoute.
        "networkpolicy.yaml": [
            edge.networkpolicy(ctx, entry["name"], entry["port"], netpol_callers(entry))
        ],
        "rbac.yaml": cluster_rbac(ctx),
        "service.yaml": [edge.default_service(ctx)],
    }


def deferred(ctx: Context) -> dict[str, list[Manifest]]:
    """The RBAC in the observability namespace."""
    return {"rbac-observability.yaml": prometheus_proxy_rbac(ctx)}


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """headlamp's negative self-test: the Job passes only while headlamp's fence refuses it."""
    docs = ctx["manifests_documents"]
    entry = ctx["container_item"]
    namespace = ctx["k8s_namespace"]
    job = digest_job(
        ctx,
        "headlamp-verify",
        role_scripts(ctx, "files/headlamp_verify.py"),
        # Keep the deadline above the control's 60s of retries and below ROLLOUT_TIMEOUT_DEFAULT.
        {"backoffLimit": 0, "activeDeadlineSeconds": 180},
        [
            {
                "name": "CONTROL_URL",
                "value": f"http://traefik.{namespace}.svc.cluster.local:80/",
            },
            {
                "name": "HEADLAMP_URL",
                "value": f"http://{entry['name']}.{namespace}.svc.cluster.local:{entry['port']}/",
            },
            {
                # Renames the Job, so Flux reruns it when the fence or the Deployment changes.
                "name": "HEADLAMP_RENDER_DIGEST8",
                "value": digest8(docs["networkpolicy.yaml"] + docs["deployment.yaml"]),
            },
        ],
    )
    return {"job.yaml": job, "rbac.yaml": [verify_sa(ctx, "headlamp-verify")]}


def _subjects(ctx: Context) -> list[Manifest]:
    """The two identities every binding names. Without the Group, a login sees an empty cluster."""
    return [
        {"kind": "ServiceAccount", "name": NAME, "namespace": ctx["k8s_namespace"]},
        {"kind": "Group", "name": ctx["headlamp_k8s_oidc_group"], "apiGroup": RBAC},
    ]


def _binding(ctx: Context, kind: str, name: str, role: str) -> Manifest:
    """The `kind` binding `name` of both subjects to `role`, a Role or ClusterRole to match."""
    return {
        "apiVersion": f"{RBAC}/v1",
        "kind": kind,
        "metadata": {"name": name},
        "roleRef": {
            "apiGroup": RBAC,
            "kind": kind.removesuffix("Binding"),
            "name": role,
        },
        "subjects": _subjects(ctx),
    }


def cluster_rbac(ctx: Context) -> list[Manifest]:
    """Read-only cluster identity: `view`, plus the cluster-scoped objects `view` leaves out."""
    rules = [
        ("", ["nodes", "namespaces", "persistentvolumes"]),
        (
            "storage.k8s.io",
            ["storageclasses", "volumeattachments", "csidrivers", "csinodes"],
        ),
        ("apiextensions.k8s.io", ["customresourcedefinitions"]),
        ("apiregistration.k8s.io", ["apiservices"]),
        ("scheduling.k8s.io", ["priorityclasses"]),
        ("node.k8s.io", ["runtimeclasses"]),
        ("networking.k8s.io", ["ingressclasses"]),
        (RBAC, ["clusterroles", "clusterrolebindings", "roles", "rolebindings"]),
        # Without this every CPU and memory column in the UI is blank.
        ("metrics.k8s.io", ["nodes", "pods"]),
        *((group, ["*"]) for group in ctx["headlamp_k8s_crd_api_groups"]),
    ]
    return [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": NAME, "namespace": ctx["k8s_namespace"]},
        },
        _binding(ctx, "ClusterRoleBinding", "headlamp-view", "view"),
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "ClusterRole",
            "metadata": {"name": "headlamp-cluster-read"},
            "rules": [
                {"apiGroups": [group], "resources": resources, "verbs": READ}
                for group, resources in rules
            ],
        },
        _binding(
            ctx, "ClusterRoleBinding", "headlamp-cluster-read", "headlamp-cluster-read"
        ),
    ]


def prometheus_proxy_rbac(ctx: Context) -> list[Manifest]:
    """The Prometheus plugin's `services/proxy` grant, in the `observability` namespace."""
    name, namespace = "headlamp-prometheus-proxy", ctx["k8s_observability_namespace"]
    binding = _binding(ctx, "RoleBinding", name, name)
    binding["metadata"]["namespace"] = namespace
    return [
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "Role",
            "metadata": {"name": name, "namespace": namespace},
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["services/proxy"],
                    # The authoriser matches the name with its port.
                    "resourceNames": ["prometheus:9090"],
                    "verbs": ["get"],
                }
            ],
        },
        binding,
    ]


def _identity_args(ctx: Context) -> list[str]:
    """The browser's identity or the pod's, never both: given both, Headlamp uses the pod's."""
    if not ctx["headlamp_k8s_oidc_enabled"]:
        # Removes Headlamp's own authentication, so Authelia's forward-auth is the only gate.
        return ["-unsafe-use-service-account-token"]
    args = [
        f"-oidc-client-id={ctx['headlamp_k8s_oidc_client_id']}",
        f"-oidc-idp-issuer-url={ctx['headlamp_k8s_oidc_issuer_url']}",
        f"-oidc-scopes={ctx['headlamp_k8s_oidc_scopes']}",
    ]
    # Omitted, not passed empty: Headlamp then builds the callback per request hostname.
    if ctx["headlamp_k8s_oidc_callback_url"]:
        args.append(f"-oidc-callback-url={ctx['headlamp_k8s_oidc_callback_url']}")
    return [*args, "-oidc-use-pkce"]


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    plugins = ctx["headlamp_k8s_plugins"]
    fetch = {
        "name": "fetch-plugins",
        "image": ctx["k8s_alpine_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": [
            "sh",
            "-c",
            "set -eu\ncd /tmp\n" + "".join(fetch_plugin(plugin) for plugin in plugins),
        ],
        "securityContext": workload.hardened_security_context(),
        "volumeMounts": [
            {"name": PLUGINS, "mountPath": "/headlamp/plugins"},
            {"name": TMP, "mountPath": "/tmp"},
        ],
        "resources": workload.container_resources(
            cpu_limit="250m", mem_limit="64Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }
    # Not an arg: the read-only ServiceAccount can read the pod spec.
    client_secret = {
        "name": "HEADLAMP_CONFIG_OIDC_CLIENT_SECRET",
        "valueFrom": {
            "secretKeyRef": {"name": "headlamp-oidc", "key": "client_secret"}
        },
    }
    container = {
        "name": NAME,
        "image": ctx["headlamp_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "args": [
            "-in-cluster",
            "-in-cluster-context-name=main",
            "-plugins-dir=/headlamp/plugins",
            f"-session-ttl={ctx['headlamp_k8s_session_ttl']}",
            *_identity_args(ctx),
        ],
        **({"env": [client_secret]} if ctx["headlamp_k8s_oidc_enabled"] else {}),
        "ports": [{"containerPort": port}],
        "securityContext": workload.hardened_security_context(),
        "volumeMounts": [
            # Headlamp writes its kubeconfig here, and the root filesystem is read-only.
            {"name": CONFIG, "mountPath": "/home/headlamp/.config"},
            {"name": TMP, "mountPath": "/tmp"},
            {"name": PLUGINS, "mountPath": "/headlamp/plugins", "readOnly": True},
        ],
        "readinessProbe": {
            "httpGet": {"path": "/", "port": port},
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": {"path": "/", "port": port},
            "initialDelaySeconds": 15,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["headlamp_k8s_cpu_limit"],
            mem_limit=ctx["headlamp_k8s_mem_limit"],
            cpu_request=ctx["headlamp_k8s_cpu_request"],
            mem_request=ctx["headlamp_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": NAME, "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {
                    # The baseline is additive, so it would widen this role's tighter fence.
                    "labels": {"app": NAME, "netpol-baseline-exempt": "true"}
                },
                "spec": {
                    # Under OIDC too: `-in-cluster` reads the cluster CA from the token mount.
                    **workload.pod_shell(
                        "homelab-best-effort",
                        service_account=NAME,
                        automount=True,
                        run_as_user=ctx["headlamp_k8s_uid"],
                        run_as_group=ctx["headlamp_k8s_gid"],
                        non_root=True,
                    ),
                    **workload.node_affinity_preference("daniel-server"),
                    **({"initContainers": [fetch]} if plugins else {}),
                    "containers": [container],
                    "volumes": [
                        {"name": CONFIG, "emptyDir": {}},
                        {"name": TMP, "emptyDir": {}},
                        {"name": PLUGINS, "emptyDir": {}},
                    ],
                },
            },
        },
    }
