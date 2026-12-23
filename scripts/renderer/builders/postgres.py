"""A single-writer Postgres that Grafana reads: its objects and the fence on its port.

airflow's warehouse and sports-db's store both build their Postgres from these shapes.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial

from renderer.builders import edge, workload
from renderer.builders.payload import repo_file
from renderer.builders.role import Context, Manifest

PORT = 5432
OFF, MIGRATE, CUTOVER = "off", "migrate", "cutover"
PHASES = (OFF, MIGRATE, CUTOVER)
RESTORE_SCRIPT = "scripts/renderer/job_files/pg_restore_from_old.sh"
RESTORE_INIT = "00-restore-from-previous.sh"
# The file the restore script leaves in PGDATA until the restore and its comparison pass.
RESTORE_MARKER = "RESTORE_INCOMPLETE"


@dataclass(frozen=True)
class Upgrade:
    """Where a role stands in its dump-and-restore move to the next Postgres major.

    `off` renders the one instance. `migrate` adds `<name>-next`, which restores the
    current instance into `claim` as it first starts. `cutover` serves `<name>` from
    `image` and `claim`.

    Attributes:
        phase: One of `PHASES`.
        image: The next major's image pin. Empty while the phase is `off`.
        claim: The next major's data claim, which the role declares in `k8s_claims`
            while the phase is not `off`. Empty while the phase is `off`.
    """

    phase: str
    image: str = ""
    claim: str = ""

    def __post_init__(self) -> None:
        if self.phase not in PHASES:
            raise ValueError(f"postgres phase {self.phase!r} is not one of {PHASES}")
        if self.phase != OFF and not (self.image and self.claim):
            raise ValueError(
                f"postgres phase {self.phase!r} needs a next image and a next claim"
            )


def upgrade(ctx: Context, prefix: str) -> Upgrade:
    """The role's upgrade, read from `<prefix>_postgres_phase` and its `next` keys.

    The role declares `<prefix>_postgres_next_image` and `<prefix>_postgres_next_claim`
    only while the phase is not `off`, so they are read only then.

    Args:
        ctx: The role's render context.
        prefix: The role's default-key prefix, such as `sports_db_k8s`.
    """
    phase = ctx[f"{prefix}_postgres_phase"]
    if phase == OFF:
        return Upgrade(OFF)
    return Upgrade(
        phase,
        ctx[f"{prefix}_postgres_next_image"],
        ctx[f"{prefix}_postgres_next_claim"],
    )


def manifests(
    ctx: Context,
    name: str,
    *,
    uid: int,
    superuser: str,
    secret: str,
    secret_env: Mapping[str, str],
    claim: str,
    init_scripts: Mapping[str, str],
    resources: Manifest,
    node: str,
    upgrade: Upgrade,
) -> list[Manifest]:
    """The objects of the Postgres `name`, and of its successor while `upgrade` moves it.

    Each instance is an init-script ConfigMap, a Service and a Deployment. The image runs
    the init scripts only on an empty data directory, so a password rotation after the
    first start is an `ALTER ROLE` by hand.

    In `migrate` the successor `<name>-next` mounts one init script that restores `name` into
    it. In `cutover` `name` itself runs on the next image and claim. A next-major instance is
    ready only once the restore's marker file is gone.

    Args:
        ctx: The role's render context.
        name: The Deployment, the Service and the `app` label, and the prefix of each volume.
        uid: The image's own `postgres` uid, which the pod runs as.
        superuser: The image's superuser, and the database it creates and probes.
        secret: The Secret every `secret_env` entry reads.
        secret_env: Each env var the container gets, mapped to its key in `secret`.
            `POSTGRES_PASSWORD` is the superuser's, and the init scripts read the rest.
        claim: The data claim.
        init_scripts: Each init script's file name, mapped to its text.
        resources: The container's `resources`.
        node: The node the pod prefers; a down node moves it, and Longhorn follows.
        upgrade: The role's phase, and the next major's image and claim.
    """
    build = partial(
        _instance,
        ctx,
        uid=uid,
        superuser=superuser,
        secret=secret,
        secret_env=secret_env,
        resources=resources,
        node=node,
    )
    if upgrade.phase == CUTOVER:
        return build(
            name,
            image=upgrade.image,
            claim=upgrade.claim,
            init_scripts=init_scripts,
            restore_gated=True,
        )
    current = build(
        name,
        image=ctx["k8s_postgres_image"],
        claim=claim,
        init_scripts=init_scripts,
    )
    if upgrade.phase == OFF:
        return current
    successor = build(
        f"{name}-next",
        image=upgrade.image,
        claim=upgrade.claim,
        init_scripts={RESTORE_INIT: repo_file(ctx, RESTORE_SCRIPT)},
        restore_gated=True,
        restore_from=name,
    )
    return [*current, *successor]


def _instance(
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
    restore_gated: bool = False,
    restore_from: str | None = None,
) -> list[Manifest]:
    """The ConfigMap, the Service and the Deployment of one Postgres instance.

    Args:
        ctx: The role's render context.
        name: The instance's Deployment, Service and `app` label. Every other parameter that
            `manifests` has means the same here.
        restore_gated: Keep the pod unready while the restore marker exists.
        restore_from: The Service of the instance that the init script restores. Sets the
            env the restore script reads.
    """
    init = f"{name}-init"
    configmap = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": init, "namespace": ctx["k8s_namespace"]},
        "data": {file: f"{text}\n" for file, text in init_scripts.items()},
    }
    probe = ["pg_isready", "-U", superuser, "-d", superuser]
    ready = {"exec": {"command": probe}}
    gated = {
        "exec": {
            "command": [
                "sh",
                "-c",
                f'test ! -e "$PGDATA/{RESTORE_MARKER}" && {" ".join(probe)}',
            ]
        }
    }
    restore_env = (
        [
            {"name": "PG_RESTORE_SOURCE_HOST", "value": restore_from},
            {"name": "PG_RESTORE_MARKER", "value": RESTORE_MARKER},
        ]
        if restore_from
        else []
    )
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
            *restore_env,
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
        "readinessProbe": {
            **(gated if restore_gated else ready),
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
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


def callers_networkpolicy(
    ctx: Context, name: str, apps: Sequence[str], upgrade: Upgrade
) -> Manifest:
    """The fence `<name>-callers`: `apps` of the role's namespace and observability's Grafana.

    In `migrate` it also admits `<name>-next`, which dials `name` while its init script
    restores it. Nothing else dials `<name>-next`, so the namespace's default-deny ingress
    fences it with no policy of its own.
    """
    # DECIDED: a Postgres callers fence stays bespoke, because Grafana reads it from the
    # observability namespace, and the callers fence (edge.networkpolicy)
    # admits same-namespace `app:` peers only.
    admitted = [*apps, f"{name}-next"] if upgrade.phase == MIGRATE else list(apps)
    own = {"matchExpressions": [{"key": "app", "operator": "In", "values": admitted}]}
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
