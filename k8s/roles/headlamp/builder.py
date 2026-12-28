"""headlamp's manifests: the Deployment, its policies, its identity, and its entry's Service and routes.

The ServiceAccount's ceiling is the dashboard's security boundary. With OIDC off the pod runs
`-unsafe-use-service-account-token`, so anything that reaches port 4466 acts as that account.
Authelia guards the IngressRoute, and the ClusterIP Service does not pass through Traefik, so
the fence admits Traefik alone and the grants are read-only.
"""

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


# `set -eu` and `sha256sum -c` make a bad download a failed pod start, never a dashboard
# that runs without the plugin.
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
        # Traefik is the only caller: every human path arrives through the IngressRoute,
        # where the Authelia middleware runs. The kubelet's probes need no rule. The callers
        # are the entry's `netpol_from`, and its `netpol_role_owned` keeps netpol-baseline
        # from rendering a second copy. The verify Job re-checks the fence on every deploy.
        "networkpolicy.yaml": [
            edge.networkpolicy(ctx, entry["name"], entry["port"], netpol_callers(entry))
        ],
        # The browser's sign-in goes through the public issuer, and `fetch-plugins` downloads
        # from GitHub. A file of its own, because the verify Job's digest covers
        # `networkpolicy.yaml` and the Job tests the callers only.
        "networkpolicy-egress.yaml": [
            edge.egress(ctx, NAME, [edge.api_server_rule(ctx)])
        ],
        "rbac.yaml": cluster_rbac(ctx),
        "service.yaml": [edge.default_service(ctx)],
    }


def deferred(ctx: Context) -> dict[str, list[Manifest]]:
    """The RBAC in the observability namespace."""
    return {"rbac-observability.yaml": prometheus_proxy_rbac(ctx)}


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """headlamp's negative self-test: the Job passes only while headlamp's fence refuses it.

    The pod is `app: headlamp-verify` in `k8s_namespace`. It dials traefik's web port as the
    control, which netpol-baseline's `traefik` fence opens to every pod, and headlamp's port,
    which headlamp's fence must refuse. So `headlamp-verify` is never a peer of headlamp's
    `netpol_from`: admitting it would open the hole the Job proves closed. The port 80 is a
    literal because traefik's defaults do not resolve in this role.

    The Job's spec carries a digest of headlamp's NetworkPolicy and Deployment. The fence is
    what the Job tests, and a roll replaces the pod the fence selects, so a change to either
    renames the Job and Flux runs it again.
    """
    docs = ctx["manifests_documents"]
    entry = ctx["container_item"]
    namespace = ctx["k8s_namespace"]
    job = digest_job(
        ctx,
        "headlamp-verify",
        role_scripts(ctx, "files/headlamp_verify.py"),
        # A flaky check fails rather than passing on a retry. The deadline is below the 600s
        # `k8s_roles.ROLLOUT_TIMEOUT_DEFAULT`: the control takes 60s of connect retries, then
        # one 5s connect.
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
                "name": "HEADLAMP_RENDER_DIGEST8",
                "value": digest8(docs["networkpolicy.yaml"] + docs["deployment.yaml"]),
            },
        ],
    )
    # No Role: the Job dials over the pod network and execs into no pod.
    return {"job.yaml": job, "rbac.yaml": [verify_sa(ctx, "headlamp-verify")]}


def _subjects(ctx: Context) -> list[Manifest]:
    """The two identities every binding names: the ServiceAccount, then the OIDC Group.

    Under OIDC Headlamp forwards the browser's `id_token` and the API server decides, so a
    login carries none of the ServiceAccount's RBAC. A binding without the Group renders an
    empty cluster: the login succeeds and every list call is Forbidden.
    `headlamp_k8s_oidc_group` is the Authelia group with the API server's groups prefix, which
    `hosts/tests/k3s/test_k3s_oidc_trusts_authelia.py` holds equal to the k3s-server host
    component's `claimMappings.groups`.
    """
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
    """Headlamp's cluster identity, read-only in two halves.

    The built-in `view` ClusterRole covers namespaced resources and leaves out `secrets`. It
    is bound cluster-wide so the UI lists every namespace. `headlamp-cluster-read` adds what
    `view` lacks: cluster-scoped objects, the metrics API and this cluster's CRD groups. No
    rule grants `secrets`, `pods/exec`, `attach` or `portforward`, which
    `tests/k8s/rbac/test_k8s_manifests_rbac.py` enforces.
    """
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
        # Readable so the "who can do what" views work and the account's own ceiling can be
        # inspected. Reading a binding grants nothing.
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
    """The grant the Prometheus plugin reads through, a deferred file in `observability`.

    The plugin asks the API server to proxy each query to the `prometheus` Service, so the
    grant is `services/proxy` on that one Service. The authoriser checks the resource name
    with its port, and an unpinned call is refused as `services "prometheus:9090" is
    forbidden`. Pinned to that name, the account cannot proxy to Loki, Tempo or the collector.
    """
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
                    "resourceNames": ["prometheus:9090"],
                    "verbs": ["get"],
                }
            ],
        },
        binding,
    ]


def _identity_args(ctx: Context) -> list[str]:
    """The flags that choose whose identity an API call carries: the browser's or the pod's.

    The two are alternatives. Both set would keep the ServiceAccount's identity for API calls
    beside a sign-in button.
    """
    if not ctx["headlamp_k8s_oidc_enabled"]:
        # Headlamp uses its own mounted token and asks for none per session. Upstream names
        # the flag unsafe because it removes Headlamp's authentication. Authelia
        # forward-auth is the perimeter, and the account is read-only.
        return ["-unsafe-use-service-account-token"]
    # Each value agrees with something outside the role: the client id with Authelia's client
    # and the API server's `audiences`, the issuer with one of its `jwt` issuers.
    args = [
        f"-oidc-client-id={ctx['headlamp_k8s_oidc_client_id']}",
        f"-oidc-idp-issuer-url={ctx['headlamp_k8s_oidc_issuer_url']}",
        f"-oidc-scopes={ctx['headlamp_k8s_oidc_scopes']}",
    ]
    # Leaving the flag out is not passing it empty: without it Headlamp builds the callback
    # per request, which serves both hostnames.
    if ctx["headlamp_k8s_oidc_callback_url"]:
        args.append(f"-oidc-callback-url={ctx['headlamp_k8s_oidc_callback_url']}")
    return [*args, "-oidc-use-pkce", "-oidc-auto-login"]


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
    # An env var, not an arg: args are part of the pod spec, which the read-only
    # ServiceAccount can read.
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
            # Headlamp writes its generated kubeconfig under its XDG config directory,
            # which a read-only root makes EROFS.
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
                    # Out of the namespace baseline: the role's own fence is tighter, and
                    # the baseline is additive.
                    "labels": {"app": NAME, "netpol-baseline-exempt": "true"}
                },
                "spec": {
                    # The token mount stays under OIDC, where the token authenticates
                    # nobody: `-in-cluster` reads the API server address and the cluster
                    # CA from it, and the pod does not start without it. Nothing may mount
                    # over the projected token's directory.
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
