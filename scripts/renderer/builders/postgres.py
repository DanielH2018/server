"""A single-writer Postgres that Grafana reads: its objects and the fence on its port.

airflow's warehouse and sports-db's store both build their Postgres from these shapes.
"""

from collections.abc import Mapping, Sequence

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest

PORT = 5432


def manifests(
    ctx: Context,
    name: str,
    *,
    image: str,
    uid: int,
    superuser: str,
    secret: str,
    secret_env: Mapping[str, str],
    claim: str,
    init_scripts: Mapping[str, str],
    resources: Manifest,
    node: str,
) -> list[Manifest]:
    """The init-script ConfigMap, the Service and the Deployment of the Postgres `name`.

    The image runs the init scripts only on an empty data directory, so a password rotation
    after the first start is an `ALTER ROLE` by hand.

    Args:
        ctx: The role's render context.
        name: The Deployment, the Service and the `app` label, and the prefix of each volume.
        image: The postgres image pin.
        uid: The image's own `postgres` uid, which the pod runs as.
        superuser: The image's superuser, and the database it creates and probes.
        secret: The Secret every `secret_env` entry reads.
        secret_env: Each env var the container gets, mapped to its key in `secret`.
            `POSTGRES_PASSWORD` is the superuser's, and the init scripts read the rest.
        claim: The data claim.
        init_scripts: Each init script's file name, mapped to its text.
        resources: The container's `resources`.
        node: The node the pod prefers; a down node moves it, and Longhorn follows.
    """
    init = f"{name}-init"
    configmap = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": init, "namespace": ctx["k8s_namespace"]},
        "data": {file: f"{text}\n" for file, text in init_scripts.items()},
    }
    ready = {"exec": {"command": ["pg_isready", "-U", superuser, "-d", superuser]}}
    container = {
        "name": name,
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": PORT}],
        "securityContext": workload.hardened_security_context(non_root=True),
        "env": [
            {"name": "POSTGRES_USER", "value": superuser},
            {"name": "POSTGRES_DB", "value": superuser},
            # The claim's root holds lost+found, and initdb refuses a non-empty directory.
            {"name": "PGDATA", "value": "/var/lib/postgresql/data/pgdata"},
            *(workload.secret_env(env, secret, key) for env, key in secret_env.items()),
        ],
        "volumeMounts": [
            {"name": f"{name}-data", "mountPath": "/var/lib/postgresql/data"},
            {
                "name": init,
                "mountPath": "/docker-entrypoint-initdb.d",
                "readOnly": True,
            },
            {"name": f"{name}-run", "mountPath": "/var/run/postgresql"},
            {"name": f"{name}-tmp", "mountPath": "/tmp"},
        ],
        "readinessProbe": {**ready, "initialDelaySeconds": 5, "periodSeconds": 10},
        "livenessProbe": {
            **ready,
            "initialDelaySeconds": 60,
            "periodSeconds": 30,
            "failureThreshold": 5,
        },
        "resources": resources,
    }
    volumes = [
        {"name": f"{name}-data", "persistentVolumeClaim": {"claimName": claim}},
        {"name": init, "configMap": {"name": init}},
        {"name": f"{name}-run", "emptyDir": {}},
        {"name": f"{name}-tmp", "emptyDir": {}},
    ]
    shell = workload.pod_shell(
        "homelab-best-effort",
        run_as_user=uid,
        run_as_group=uid,
        fs_group=uid,
        non_root=True,
    )
    deployment = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "spec": {
            # One RWO claim and one writer: a rolling update would deadlock on the volume.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": name}},
            "template": {
                "metadata": {"labels": {"app": name, "netpol-baseline": "enforced"}},
                "spec": {
                    **shell,
                    **workload.node_affinity_preference(node),
                    "containers": [container],
                    "volumes": volumes,
                },
            },
        },
    }
    service = edge.service(ctx, name, PORT, port_name="postgres")
    return [configmap, service, deployment]


def callers_networkpolicy(ctx: Context, name: str, apps: Sequence[str]) -> Manifest:
    """The fence `<name>-callers`: `apps` of the role's namespace and observability's Grafana."""
    # DECIDED: a Postgres callers fence stays bespoke, because Grafana reads it from the
    # observability namespace, and the callers fence (edge.networkpolicy)
    # admits same-namespace `app:` peers only.
    own = {"matchExpressions": [{"key": "app", "operator": "In", "values": list(apps)}]}
    observability = {"kubernetes.io/metadata.name": ctx["k8s_observability_namespace"]}
    # One list item, so the two selectors AND: grafana, and only inside observability.
    grafana = {
        "namespaceSelector": {"matchLabels": observability},
        "podSelector": {"matchLabels": {"app": "grafana"}},
    }
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": f"{name}-callers", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "podSelector": {"matchLabels": {"app": name}},
            "policyTypes": ["Ingress"],
            "ingress": [
                {
                    "from": [{"podSelector": own}, grafana],
                    "ports": [{"protocol": "TCP", "port": PORT}],
                }
            ],
        },
    }
