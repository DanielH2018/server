"""observability's Grafana: the server, its dashboard ConfigMaps and its Postgres datasources."""

from renderer.builders import edge, workload
from renderer.builders.payload import payload, role_file
from renderer.builders.role import Context, Manifest
from renderer.template_filters.grafana_dashboards import grafana_deploy_annotated

from .common import _block, _checksum, _config, _configmap, _metadata, _probe, _workload


def dashboards(ctx: Context) -> list[Manifest]:
    """Grafana's dashboards, one ConfigMap per `observability_dashboard_folders` entry.

    Each holds its folder's boards under their file names, and `grafana` mounts it at
    /var/lib/grafana/dashboards/homelab/<folder>. One ConfigMap per folder, because an
    object caps at 1 MiB and the Infrastructure folder alone is about 600 KB.
    tests/services/dashboards/test_dashboard_configmaps.py holds every one under the cap.

    Each board passes through `grafana_deploy_annotated`, which adds the two
    deploy-annotation queries and writes the JSON with sorted keys, so an unchanged board
    renders the same bytes.

    Flux applies these server-side, which writes no `last-applied-configuration` annotation.
    A client-side apply would copy each object into one capped at 262144 bytes.
    """
    return [
        _configmap(
            ctx,
            f"grafana-dashboards-{folder.lower()}",
            {
                board: grafana_deploy_annotated(
                    role_file(ctx, f"files/dashboards/{folder}/{board}"),
                    ctx["observability_loki_homelab_uid"],
                    ctx["observability_deploy_annotation_expr"],
                    ctx["observability_flux_deploy_annotation_expr"],
                )
                for board in boards
            },
        )
        for folder, boards in sorted(ctx["observability_dashboard_folders"].items())
    ]


# Each Postgres Grafana reads, mapped to the `templates/config/` file that declares it.
POSTGRES_DATASOURCES = {
    "sports": "grafana-sports-datasource.yaml.j2",
    "warehouse": "grafana-warehouse-datasource.yaml.j2",
}


def postgres_datasource(ctx: Context, name: str) -> Manifest:
    """The Secret `grafana-<name>-datasource`: Grafana's read-only view of one Postgres.

    A provisioning file in a Secret, not in the `grafana-provisioning` ConfigMap, because it
    carries the reader's password. Grafana's projected datasources volume mounts its
    `<name>.yaml` beside `datasources.yaml`.

    Each reader holds SELECT and nothing else: `warehouse_reader` on the warehouse's source
    schemas (k8s/roles/airflow/files/postgres-init/10-warehouse.sh), and `sports_reader` on
    the `sports` database's tables (k8s/roles/sports-db/files/postgres-init/10-sports.sh).
    Each store's `<store>-callers` fence admits Grafana on 5432
    (scripts/renderer/builders/postgres.py:callers_networkpolicy).
    """
    template = f"config/{POSTGRES_DATASOURCES[name]}"
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": _metadata(ctx, f"grafana-{name}-datasource"),
        "type": "Opaque",
        "stringData": {f"{name}.yaml": payload(ctx, template)},
    }


def grafana(ctx: Context) -> list[Manifest]:
    """Grafana's provisioning ConfigMap, its Deployment and its Service."""
    domain = ctx["domain"]
    datasources = _config(ctx, "grafana-datasources.yaml.j2")
    providers = _config(ctx, "grafana-dashboards.yaml.j2")
    folders = list(ctx["observability_dashboard_folders"])
    image = {
        "image": ctx["observability_k8s_grafana_image"],
        "imagePullPolicy": "IfNotPresent",
        "securityContext": workload.hardened_security_context(non_root=True),
    }

    def env(name: str, value: str) -> Manifest:
        return {"name": name, "value": value}

    def secret_env(name: str, key: str) -> Manifest:
        return {
            "name": name,
            "valueFrom": {"secretKeyRef": {"name": "grafana-admin", "key": key}},
        }

    def oauth(name: str, value: str) -> Manifest:
        return env(f"GF_AUTH_GENERIC_OAUTH_{name}", value)

    admin_password = secret_env("GF_SECURITY_ADMIN_PASSWORD", "password")
    # The root filesystem is read-only, so the default `console file` log mode would fail
    # opening /var/log/grafana/grafana.log on every start.
    log_to_console = env("GF_LOG_MODE", "console")
    data = {"name": "grafana-data", "mountPath": "/var/lib/grafana"}
    tmp = {"name": "grafana-tmp", "mountPath": "/tmp"}
    # Writes the SOPS admin password into Grafana's database before the server starts.
    # GF_SECURITY_ADMIN_PASSWORD is read only when Grafana initialises a new database, so
    # without this a rotated grafana_admin_password rolls the pod and the admin login keeps
    # the old one. `reset-admin-password` writes the database directly and needs no
    # knowledge of the current password. A rotation reaches it through `checksum/restart`,
    # which moves with the Secret, and every other start writes the same value again.
    #
    # No server runs beside it: grafana is Recreate, so the old pod is gone before this
    # init runs, and the CLI's own `Migrate` pass has the SQLite file to itself. On an
    # empty data directory it creates the database and the admin user, so a fresh claim
    # boots too. The password goes in on stdin, so it never appears in the process list.
    #
    # DECIDED: a failed reset blocks Grafana's start, with no `|| true`. Swallowing the
    # exit would let Grafana serve with a stale admin password and say nothing, which is
    # the silent divergence this initContainer exists to remove. The CLI's inputs are the
    # image, the Secret and the database. A change to the first two rolls the pod in a
    # deploy, so a failure shows up at that deploy's rollout wait, not at a later eviction.
    # Grafana is not the paging path: Alertmanager pages without it. Not-ready dashboards
    # are therefore an outage the operator sees, and that is the trade taken over a login
    # that quietly stops working.
    reset = {
        "name": "admin-password",
        **image,
        "command": [
            "sh",
            "-c",
            'printf %s "$GF_SECURITY_ADMIN_PASSWORD" | '
            "grafana cli admin reset-admin-password --password-from-stdin",
        ],
        "env": [admin_password, log_to_console],
        "volumeMounts": [data, tmp],
        "resources": workload.container_resources(
            cpu_limit="500m", mem_limit="512Mi", cpu_request="50m", mem_request="128Mi"
        ),
    }
    container = {
        "name": "grafana",
        **image,
        "env": [
            admin_password,
            log_to_console,
            # Authelia authenticates every request that reaches the route, but the login
            # page stays on: a Grafana with anonymous admin would be open to anything that
            # reaches it in-cluster.
            env("GF_USERS_ALLOW_SIGN_UP", "false"),
            # root_url alone sets the OAuth callback, so only one route, the LAN name, can
            # carry an OIDC login.
            env("GF_SERVER_ROOT_URL", f"https://grafana.local.{domain}/"),
            oauth("ENABLED", "true"),
            oauth("NAME", "Authelia"),
            oauth("CLIENT_ID", "grafana"),
            secret_env("GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET", "oidc_client_secret"),
            # `role_attribute_path` reads `groups`. Without the scope every user lands
            # Viewer, with no error.
            oauth("SCOPES", "openid profile email groups"),
            # Authelia derives its issuer from the request host, so all three URLs use the
            # LAN portal name.
            oauth("AUTH_URL", f"https://auth.local.{domain}/api/oidc/authorization"),
            oauth("TOKEN_URL", f"https://auth.local.{domain}/api/oidc/token"),
            oauth("API_URL", f"https://auth.local.{domain}/api/oidc/userinfo"),
            # Pairs with `require_pkce: true` on the Authelia client, or authorize is
            # rejected.
            oauth("USE_PKCE", "true"),
            oauth("LOGIN_ATTRIBUTE_PATH", "preferred_username"),
            # Authelia's `admins` maps to Admin and everyone else to Viewer, so a group
            # change cannot lock anyone out.
            oauth(
                "ROLE_ATTRIBUTE_PATH",
                "contains(groups[*], 'admins') && 'Admin' || 'Viewer'",
            ),
            # GF_AUTH_DISABLE_LOGIN_FORM and auto-login are absent on purpose. The public
            # route cannot complete OAuth while root_url names the LAN host, so the form
            # is its way in and the break-glass path.
            env("GF_ANALYTICS_REPORTING_ENABLED", "false"),
            env("GF_ANALYTICS_CHECK_FOR_UPDATES", "false"),
        ],
        "ports": [{"name": "http", "containerPort": 3000}],
        "volumeMounts": [
            {
                "name": "grafana-provisioning-datasources",
                "mountPath": "/etc/grafana/provisioning/datasources",
            },
            {
                "name": "grafana-provisioning-dashboards",
                "mountPath": "/etc/grafana/provisioning/dashboards",
            },
            # The provisioner reads a changed board ConfigMap in place, so none carries a
            # checksum.
            *(
                {
                    "name": f"dashboards-{folder.lower()}",
                    "mountPath": f"/var/lib/grafana/dashboards/homelab/{folder}",
                }
                for folder in folders
            ),
            data,
            tmp,
        ],
        "readinessProbe": _probe("/api/health", 3000, 20, 10),
        "livenessProbe": _probe(
            "/api/health", 3000, 30, 30, timeoutSeconds=5, failureThreshold=6
        ),
        # 2Gi: a browser opening four dashboards OOMKills at 512Mi and at 1Gi, exit 137
        # with a clean log.
        "resources": workload.container_resources(
            cpu_limit="1", mem_limit="2Gi", cpu_request="50m", mem_request="576Mi"
        ),
    }

    def item(key: str) -> list[Manifest]:
        return [{"key": key, "path": key}]

    pod = {
        **workload.pod_shell(
            "homelab-best-effort", run_as_user=472, run_as_group=472, fs_group=472
        ),
        # Prefers daniel-box, where the role's other pods run, so the
        # observability-prepull Job (`flux_prepull_workloads`) has a node to pull onto. A
        # preference, so Grafana still schedules with daniel-box cordoned, at a cold pull.
        **workload.node_affinity_preference(ctx["k8s_primary_node"]),
        "initContainers": [reset],
        "containers": [container],
        "volumes": [
            # Projected, not mounted whole: a whole mount puts datasources.yaml where
            # dashboards are parsed.
            {
                "name": "grafana-provisioning-datasources",
                "projected": {
                    "sources": [
                        {
                            "configMap": {
                                "name": "grafana-provisioning",
                                "items": item("datasources.yaml"),
                            }
                        },
                        *(
                            {
                                "secret": {
                                    "name": f"grafana-{name}-datasource",
                                    "items": item(f"{name}.yaml"),
                                }
                            }
                            for name in POSTGRES_DATASOURCES
                        ),
                    ]
                },
            },
            {
                "name": "grafana-provisioning-dashboards",
                "configMap": {
                    "name": "grafana-provisioning",
                    "items": item("dashboards.yaml"),
                },
            },
            *(
                {
                    "name": f"dashboards-{folder.lower()}",
                    "configMap": {"name": f"grafana-dashboards-{folder.lower()}"},
                }
                for folder in folders
            ),
            {
                "name": "grafana-data",
                "persistentVolumeClaim": {"claimName": "grafana-data"},
            },
            {"name": "grafana-tmp", "emptyDir": {}},
        ],
    }
    checksum = _checksum(
        f"  datasources.yaml: |\n{_block(datasources)}"
        f"  dashboards.yaml: |\n{_block(providers)}"
    )
    return [
        _configmap(
            ctx,
            "grafana-provisioning",
            {"datasources.yaml": datasources, "dashboards.yaml": providers},
        ),
        # Recreate: an RWO claim on one node leaves a rolling update's new pod Pending.
        _workload(
            ctx, "Deployment", "grafana", pod, strategy="Recreate", annotations=checksum
        ),
        edge.service(
            ctx,
            "grafana",
            3000,
            port_name="http",
            namespace=ctx["k8s_observability_namespace"],
        ),
    ]
