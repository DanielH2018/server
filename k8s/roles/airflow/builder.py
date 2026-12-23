"""airflow's manifests: four Deployments, the task pod template, a CronJob and their fences."""

from collections.abc import Mapping, Sequence

from renderer.builders import edge, postgres, workload
from renderer.builders.payload import role_file
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.manifest_yaml import dump_manifests
from renderer.template_filters.homepage_tiles import netpol_callers


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    entry = ctx["container_item"]
    fences = entry["netpol_fences"]
    health = next(fence for fence in fences if fence["app"] == "airflow-scheduler")
    callers = netpol_callers(entry)
    return {
        "admission-policy.yaml": task_pod_policy(ctx),
        "cronjob-db-clean.yaml": [db_clean_cronjob(ctx)],
        "deployment-dag-processor.yaml": [dag_processor_deployment(ctx)],
        "deployment-scheduler.yaml": [scheduler_deployment(ctx, health["port"])],
        "deployment.yaml": [api_deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "networkpolicy-postgres.yaml": [
            postgres.callers_networkpolicy(
                ctx,
                "airflow-postgres",
                [
                    "airflow",
                    "airflow-scheduler",
                    "airflow-dag-processor",
                    "airflow-task",
                    "airflow-db-clean",
                ],
                postgres.upgrade(ctx, "airflow_k8s"),
            )
        ],
        # The execution API that task pods call, and the scheduler's health server. The
        # entry's `netpol_role_owned` keeps netpol-baseline from rendering a second copy.
        "networkpolicy.yaml": [
            edge.networkpolicy(ctx, entry["name"], entry["port"], callers),
            edge.networkpolicy(ctx, health["app"], health["port"], health["from"]),
        ],
        "pod-template.yaml": [pod_template_configmap(ctx)],
        "postgres.yaml": _postgres(ctx),
        "rbac.yaml": rbac(ctx),
        # The scheduler's health server, by name, for the blackbox-extra probe.
        "service-scheduler.yaml": [edge.service(ctx, health["app"], health["port"])],
        "service.yaml": [edge.default_service(ctx)],
    }


def _configmap(ctx: Context, name: str, data: Manifest) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "data": data,
    }


def _values(values: Mapping[str, str]) -> list[Manifest]:
    """An env list holding each name of `values` with its literal value."""
    return [{"name": name, "value": value} for name, value in values.items()]


def _secret_env(name: str, key: str | None = None) -> Manifest:
    """The env var `name`, read from `key` of the `airflow` Secret; `key` is `name` for None."""
    ref = {"name": "airflow", "key": key or name}
    return {"name": name, "valueFrom": {"secretKeyRef": ref}}


def _env(ctx: Context, platform: bool) -> list[Manifest]:
    """The env every Airflow container shares, then the credentials of its kind.

    A `platform` container gets the metadata database and the JWT secret. A task pod gets
    the warehouse and sports-db connections. A source's credential reaches only the task that
    reads it, through its `executor_config`.
    """
    namespace = ctx["k8s_namespace"]
    entry = ctx["container_item"]
    api = f"http://airflow.{namespace}.svc.cluster.local:{entry['port']}"
    postgres_host = f"airflow-postgres.{namespace}.svc.cluster.local:5432"
    shared = _values(
        {
            "AIRFLOW__CORE__EXECUTOR": "KubernetesExecutor",
            "AIRFLOW__CORE__DAGS_FOLDER": "/opt/dags",
            "AIRFLOW__CORE__LOAD_EXAMPLES": "False",
            # A new DAG starts its catchup on deploy instead of waiting for a click.
            "AIRFLOW__CORE__DAGS_ARE_PAUSED_AT_CREATION": "False",
            "AIRFLOW__CORE__DEFAULT_TIMEZONE": "utc",
            "AIRFLOW__CORE__PARALLELISM": str(ctx["airflow_k8s_parallelism"]),
            # Unset, Airflow derives it from the public base URL behind Authelia, which no
            # task pod can pass.
            "AIRFLOW__CORE__EXECUTION_API_SERVER_URL": f"{api}/execution/",
            # DECIDED: every caller is an admin. Authelia two_factor is the login, and the simple auth
            # manager also admits task pods and the callers the NetworkPolicy lets in (operator, 2026-12-09).
            "AIRFLOW__CORE__SIMPLE_AUTH_MANAGER_ALL_ADMINS": "True",
            "AIRFLOW__API__EXPOSE_CONFIG": "False",
            "AIRFLOW__API__BASE_URL": f"https://{entry['hostname']}.{ctx['domain']}",
            "AIRFLOW__KUBERNETES_EXECUTOR__NAMESPACE": namespace,
            "AIRFLOW__KUBERNETES_EXECUTOR__POD_TEMPLATE_FILE": f"{TEMPLATE_DIR}/pod-template.yaml",
            # The provider's default False keeps crashed pods. Their logs are in Loki.
            "AIRFLOW__KUBERNETES_EXECUTOR__DELETE_WORKER_PODS_ON_FAILURE": "True",
            # A DAG's `executor_config` reads it to run a task on the sports image.
            "SPORTS_IMAGE": workload.built_image(ctx, "sports"),
        }
    )
    if platform:
        conn = f"postgresql+psycopg2://airflow:$(AIRFLOW_POSTGRES_PASSWORD)@{postgres_host}/airflow"
        return [
            *shared,
            _secret_env("AIRFLOW_POSTGRES_PASSWORD"),
            *_values({"AIRFLOW__DATABASE__SQL_ALCHEMY_CONN": conn}),
            _secret_env("AIRFLOW__API_AUTH__JWT_SECRET"),
        ]
    conn = f"postgresql://warehouse_writer:$(WAREHOUSE_WRITER_PASSWORD)@{postgres_host}/warehouse"
    sports_host = f"sports-db.{namespace}.svc.cluster.local:5432"
    sports = (
        f"postgresql://sports_writer:$(SPORTS_WRITER_PASSWORD)@{sports_host}/sports"
    )
    return [
        *shared,
        _secret_env("WAREHOUSE_WRITER_PASSWORD"),
        *_values({"AIRFLOW_CONN_WAREHOUSE": conn}),
        _secret_env("SPORTS_WRITER_PASSWORD"),
        *_values({"AIRFLOW_CONN_SPORTS": sports}),
    ]


TEMPLATE = "airflow-pod-template"
TEMPLATE_DIR = f"/opt/{TEMPLATE}"
TASK_POD_POLICY = "airflow-task-pods"


def _mounts(with_template: bool = True) -> list[Manifest]:
    """An Airflow container's mounts: its home, /tmp and, for a platform one, the pod template."""
    template = {"name": TEMPLATE, "mountPath": TEMPLATE_DIR, "readOnly": True}
    return [
        {"name": "airflow-home", "mountPath": "/opt/airflow"},
        {"name": "airflow-tmp", "mountPath": "/tmp"},
        *([template] if with_template else []),
    ]


def _volumes(with_template: bool = True) -> list[Manifest]:
    """The volumes behind `_mounts`."""
    template = {"name": TEMPLATE, "configMap": {"name": TEMPLATE}}
    return [
        {"name": "airflow-home", "emptyDir": {}},
        {"name": "airflow-tmp", "emptyDir": {}},
        *([template] if with_template else []),
    ]


def _resources(ctx: Context, component: str) -> Manifest:
    """The `resources` of `component`, from its four `airflow_k8s_<component>_*` defaults."""
    keys = ("cpu_limit", "mem_limit", "cpu_request", "mem_request")
    return workload.container_resources(
        **{key: ctx[f"airflow_k8s_{component}_{key}"] for key in keys}
    )


def _container(
    ctx: Context,
    name: str,
    args: list[str],
    resources: Manifest,
    env: Sequence[Manifest] = (),
    **fields: object,
) -> Manifest:
    """A platform container: the role's image running `args`, with the shared env and mounts.

    `env` adds to the shared env, and `fields` holds the other fields, such as probes.
    """
    return {
        "name": name,
        "image": workload.built_image(ctx, "airflow"),
        "imagePullPolicy": "IfNotPresent",
        "args": args,
        "securityContext": workload.hardened_security_context(non_root=True),
        "env": [*_env(ctx, platform=True), *env],
        "volumeMounts": _mounts(),
        **fields,
        "resources": resources,
    }


def _wait_for_migrations(ctx: Context) -> Manifest:
    # Only the scheduler's init container runs `airflow db migrate`. The others wait.
    args = ["airflow", "db", "check-migrations", "--migration-wait-timeout", "600"]
    resources = workload.container_resources("500m", "512Mi", "25m", "192Mi")
    return _container(ctx, "airflow-wait-for-migrations", args, resources)


def _job_check(job_type: str) -> Manifest:
    """The liveness probe that asks Airflow whether this pod's `job_type` job is alive."""
    command = ["airflow", "jobs", "check", "--job-type", job_type, "--local"]
    return {
        "exec": {"command": command},
        "initialDelaySeconds": 120,
        "periodSeconds": 60,
        "timeoutSeconds": 30,
        "failureThreshold": 5,
    }


def _pod_shell(uid: int, service_account: str | None = None) -> Manifest:
    """The pod shell of every Airflow pod: best-effort, non-root as `uid`, with its fsGroup."""
    return workload.pod_shell(
        "homelab-best-effort",
        service_account=service_account,
        automount=True if service_account else None,
        run_as_user=uid,
        run_as_group=uid,
        fs_group=uid,
        non_root=True,
    )


def _deployment(
    ctx: Context,
    name: str,
    strategy: str,
    uid: int,
    pod: Manifest,
    service_account: str | None = None,
    replicas: int = 1,
) -> Manifest:
    """A Deployment `name` that prefers the role's node and runs as `uid`.

    `pod` holds the containers and volumes. A `service_account` mounts its token.
    """
    shell = _pod_shell(uid, service_account)
    affinity = workload.node_affinity_preference(ctx["airflow_k8s_node"])
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell(strategy),
            "replicas": replicas,
            "selector": {"matchLabels": {"app": name}},
            "template": {
                "metadata": {"labels": {"app": name, "netpol-baseline": "enforced"}},
                "spec": {**shell, **affinity, **pod},
            },
        },
    }


def _platform_deployment(
    ctx: Context,
    strategy: str,
    init: Manifest,
    container: Manifest,
    service_account: str | None = None,
) -> Manifest:
    """The Deployment of one Airflow component, named for `container`.

    It runs no replica while Postgres migrates, so nothing writes to 17 during the dump.
    """
    pod = {"initContainers": [init], "containers": [container], "volumes": _volumes()}
    uid = ctx["airflow_k8s_uid"]
    replicas = 0 if _postgres_migrating(ctx) else 1
    return _deployment(
        ctx, container["name"], strategy, uid, pod, service_account, replicas
    )


def api_deployment(ctx: Context) -> Manifest:
    """The api-server: the UI behind Authelia, and the execution API every task pod reports to."""
    port = ctx["container_item"]["port"]
    # Unauthenticated by design in Airflow 3: it reports metadatabase and scheduler health.
    health = {"httpGet": {"path": "/api/v2/monitor/health", "port": port}}
    container = _container(
        ctx,
        "airflow",
        ["airflow", "api-server", "--port", str(port), "--workers", "1"],
        _resources(ctx, "api"),
        ports=[{"containerPort": port}],
        readinessProbe={
            **health,
            "initialDelaySeconds": 20,
            "periodSeconds": 10,
            "timeoutSeconds": 5,
        },
        livenessProbe={
            **health,
            "initialDelaySeconds": 90,
            "periodSeconds": 30,
            "timeoutSeconds": 10,
            "failureThreshold": 5,
        },
    )
    init = _wait_for_migrations(ctx)
    return _platform_deployment(ctx, "RollingUpdate", init, container, "airflow-api")


def scheduler_deployment(ctx: Context, health_port: int) -> Manifest:
    resources = workload.container_resources("1", "768Mi", "50m", "256Mi")
    args = ["airflow", "db", "migrate"]
    migrate = _container(ctx, "airflow-db-migrate", args, resources)
    port = str(health_port)
    container = _container(
        ctx,
        "airflow-scheduler",
        ["airflow", "scheduler"],
        _resources(ctx, "scheduler"),
        ports=[{"containerPort": health_port}],
        env=_values(
            {
                "AIRFLOW__SCHEDULER__ENABLE_HEALTH_CHECK": "True",
                "AIRFLOW__SCHEDULER__SCHEDULER_HEALTH_CHECK_SERVER_PORT": port,
            }
        ),
        livenessProbe=_job_check("SchedulerJob"),
    )
    # One scheduler and one migrator: a rolling update would run two against one schema.
    account = "airflow-scheduler"
    return _platform_deployment(ctx, "Recreate", migrate, container, account)


def dag_processor_deployment(ctx: Context) -> Manifest:
    """Parses the DAG files baked into the image and writes them to the metadata database."""
    container = _container(
        ctx,
        "airflow-dag-processor",
        ["airflow", "dag-processor"],
        _resources(ctx, "dag_processor"),
        livenessProbe=_job_check("DagProcessorJob"),
    )
    init = _wait_for_migrations(ctx)
    return _platform_deployment(ctx, "RollingUpdate", init, container)


def db_clean_cronjob(ctx: Context) -> Manifest:
    uid = ctx["airflow_k8s_uid"]
    keep_days = ctx["airflow_k8s_db_clean_keep_days"]
    cutoff = f"$(date -u -d '{keep_days} days ago' +%Y-%m-%dT%H:%M:%S+00:00)"
    # --skip-archive: without it the deleted rows move to `_airflow_deleted__*` tables in
    # the same database.
    clean = f'exec airflow db clean --clean-before-timestamp "{cutoff}" --skip-archive --yes'
    resources = workload.container_resources("1", "768Mi", "50m", "256Mi")
    container = _container(ctx, "airflow-db-clean", ["bash", "-c", clean], resources)
    shell = _pod_shell(uid)
    labels = {"app": "airflow-db-clean", "netpol-baseline": "enforced"}
    pod = {
        "restartPolicy": "Never",
        **shell,
        "containers": [container],
        "volumes": _volumes(),
    }
    suspend = {"suspend": True} if _postgres_migrating(ctx) else {}
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {"name": "airflow-db-clean", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **suspend,
            "schedule": ctx["airflow_k8s_db_clean_schedule"],
            "timeZone": "UTC",
            "concurrencyPolicy": "Forbid",
            "startingDeadlineSeconds": 3600,
            "successfulJobsHistoryLimit": 1,
            "failedJobsHistoryLimit": 1,
            "jobTemplate": {
                "spec": {
                    "activeDeadlineSeconds": 1800,
                    "ttlSecondsAfterFinished": 86400,
                    "backoffLimit": 0,
                    "template": {"metadata": {"labels": labels}, "spec": pod},
                }
            },
        },
    }


def pod_template_configmap(ctx: Context) -> Manifest:
    """The ConfigMap holding the Pod the KubernetesExecutor starts each task from."""
    uid = ctx["airflow_k8s_uid"]
    container = {
        # The executor requires this name.
        "name": "base",
        "image": workload.built_image(ctx, "airflow"),
        "imagePullPolicy": "IfNotPresent",
        # The executor sets only `args`, so this replaces the ENTRYPOINT and keeps its two
        # parts. The sleep keeps the pod's log on disk past Alloy's discovery throttle, or
        # a fast-deleted pod never reaches Loki.
        "command": [
            "/usr/bin/dumb-init",
            "--",
            "/bin/bash",
            "-c",
            '/entrypoint "$@"; status=$?; sleep 15; exit "$status"',
            "base",
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "env": _env(ctx, platform=False),
        "volumeMounts": _mounts(with_template=False),
        "resources": _resources(ctx, "task"),
    }
    security = {
        "runAsNonRoot": True,
        "runAsUser": uid,
        "runAsGroup": uid,
        "fsGroup": uid,
    }
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"labels": {"app": "airflow-task", "netpol-baseline": "enforced"}},
        "spec": {
            "restartPolicy": "Never",
            "enableServiceLinks": False,
            "priorityClassName": "homelab-best-effort",
            "serviceAccountName": "airflow-task",
            "automountServiceAccountToken": False,
            "securityContext": security,
            **workload.node_affinity_preference(ctx["airflow_k8s_node"]),
            "containers": [container],
            "volumes": _volumes(with_template=False),
        },
    }
    data = {"pod-template.yaml": dump_manifests([pod])}
    return _configmap(ctx, TEMPLATE, data)


# Every Secret key a task pod may read, as `<Secret>/<key>`: the template's two passwords, then
# the credentials the DAGs name in their `executor_config`.
TASK_SECRET_KEYS = (
    "airflow/WAREHOUSE_WRITER_PASSWORD",
    "airflow/SPORTS_WRITER_PASSWORD",
    "airflow/GITHUB_TOKEN",
    "airflow/HA_TOKEN",
    "airflow/HC_PING_KEY",
    "pihole-env/FTLCONF_webserver_api_password",
)


def task_pod_policy(ctx: Context) -> list[Manifest]:
    """The policy on what the scheduler writes to pods, and its binding.

    Each validation is the shape `pod_template_configmap` and the DAGs' `executor_config` give
    a task pod. The match condition names the scheduler's ServiceAccount alone. The label rule
    reads the pod before the write and after it.

    The binding's action is `Audit`, which writes each failed validation to the API server's
    audit log. Under `failurePolicy: Fail` an expression that errors takes the same action.
    """
    account = f"system:serviceaccount:{ctx['k8s_namespace']}:airflow-scheduler"
    images = [
        f"c.image.startsWith('{ctx['k8s_ghcr_pull_host']}/{name}:')"
        for name in ("airflow", "sports")
    ]
    secret_keys = ", ".join(f"'{key}'" for key in TASK_SECRET_KEYS)

    def is_task(pod: str) -> str:
        labels = f"{pod}.metadata.labels"
        return (
            f"(has({labels}) && 'app' in {labels} && {labels}['app'] == 'airflow-task')"
        )

    def validation(expression: str, message: str) -> Manifest:
        return {
            "expression": f"request.operation == 'DELETE' || ({expression})",
            "message": message,
        }

    policy = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicy",
        "metadata": {"name": TASK_POD_POLICY},
        "spec": {
            "failurePolicy": "Fail",
            "matchConstraints": {
                "resourceRules": [
                    {
                        "apiGroups": [""],
                        "apiVersions": ["v1"],
                        "resources": ["pods"],
                        "operations": ["CREATE", "UPDATE", "DELETE"],
                    }
                ]
            },
            "matchConditions": [
                {
                    "name": "airflow-scheduler-service-account",
                    "expression": f"request.userInfo.username == '{account}'",
                }
            ],
            "variables": [
                {
                    "name": "containers",
                    "expression": "object.spec.containers + "
                    "(has(object.spec.initContainers) ? object.spec.initContainers : [])",
                },
            ],
            "validations": [
                {
                    "expression": f"(request.operation == 'CREATE' || {is_task('oldObject')})\n"
                    f" && (request.operation == 'DELETE' || {is_task('object')})",
                    "message": "the Airflow scheduler writes only pods labelled app: airflow-task",
                },
                validation(
                    f"variables.containers.all(c, {' || '.join(images)})",
                    "an Airflow task pod runs only the airflow and sports images",
                ),
                validation(
                    "has(object.spec.securityContext)\n"
                    " && has(object.spec.securityContext.runAsNonRoot)\n"
                    " && object.spec.securityContext.runAsNonRoot\n"
                    " && variables.containers.all(c, has(c.securityContext)\n"
                    "  && !(has(c.securityContext.runAsNonRoot) && !c.securityContext.runAsNonRoot)\n"
                    "  && !(has(c.securityContext.privileged) && c.securityContext.privileged)\n"
                    "  && has(c.securityContext.allowPrivilegeEscalation)\n"
                    "  && !c.securityContext.allowPrivilegeEscalation)",
                    "an Airflow task pod runs unprivileged, as a non-root user",
                ),
                validation(
                    "variables.containers.all(c, !has(c.securityContext)\n"
                    "  || !has(c.securityContext.capabilities)\n"
                    "  || !has(c.securityContext.capabilities.add)\n"
                    "  || c.securityContext.capabilities.add == [])",
                    "an Airflow task pod adds no Linux capability",
                ),
                validation(
                    "!(has(object.spec.hostNetwork) && object.spec.hostNetwork)\n"
                    " && !(has(object.spec.hostPID) && object.spec.hostPID)\n"
                    " && !(has(object.spec.hostIPC) && object.spec.hostIPC)",
                    "an Airflow task pod shares no host namespace",
                ),
                validation(
                    "has(object.spec.serviceAccountName)\n"
                    " && object.spec.serviceAccountName == 'airflow-task'\n"
                    " && has(object.spec.automountServiceAccountToken)\n"
                    " && !object.spec.automountServiceAccountToken",
                    "an Airflow task pod runs as airflow-task and mounts no token",
                ),
                validation(
                    "!has(object.spec.volumes) || object.spec.volumes.all(v, has(v.emptyDir))",
                    "an Airflow task pod mounts only emptyDir volumes",
                ),
                validation(
                    "variables.containers.all(c, !has(c.envFrom)\n"
                    "  && (!has(c.env) || c.env.all(e, !has(e.valueFrom)\n"
                    "   || !has(e.valueFrom.secretKeyRef)\n"
                    "   || (e.valueFrom.secretKeyRef.name + '/' + e.valueFrom.secretKeyRef.key)\n"
                    f"    in [{secret_keys}])))",
                    "an Airflow task pod reads only the Secret keys its DAGs name",
                ),
            ],
        },
    }
    binding = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicyBinding",
        "metadata": {"name": TASK_POD_POLICY},
        "spec": {"policyName": TASK_POD_POLICY, "validationActions": ["Audit"]},
    }
    return [policy, binding]


def _postgres_migrating(ctx: Context) -> bool:
    return ctx["airflow_k8s_postgres_phase"] == postgres.MIGRATE


def _postgres(ctx: Context) -> list[Manifest]:
    """The Postgres holding the `airflow` metadata database and the `warehouse` database."""
    init = role_file(ctx, "files/postgres-init/10-warehouse.sh")
    return postgres.manifests(
        ctx,
        "airflow-postgres",
        uid=ctx["airflow_k8s_postgres_uid"],
        superuser="airflow",
        secret="airflow",
        secret_env={
            "POSTGRES_PASSWORD": "AIRFLOW_POSTGRES_PASSWORD",
            "WAREHOUSE_WRITER_PASSWORD": "WAREHOUSE_WRITER_PASSWORD",
            "WAREHOUSE_READER_PASSWORD": "WAREHOUSE_READER_PASSWORD",
        },
        claim=ctx["airflow_k8s_postgres_claim"],
        init_scripts={"10-warehouse.sh": init},
        resources=_resources(ctx, "postgres"),
        node=ctx["airflow_k8s_node"],
        upgrade=postgres.upgrade(ctx, "airflow_k8s"),
    )


def _account(ctx: Context, name: str, automount: bool | None = None) -> Manifest:
    """The ServiceAccount `name`. `automount` False mounts its token in no pod."""
    token = {} if automount is None else {"automountServiceAccountToken": automount}
    return {
        "apiVersion": "v1",
        "kind": "ServiceAccount",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        **token,
    }


def _grant(
    ctx: Context, name: str, rules: list[Manifest], namespace: str | None = None
) -> list[Manifest]:
    """A Role `name` holding `rules`, bound to the ServiceAccount `name`.

    `namespace` is where the grant applies, and the account's own for None.
    """
    group = "rbac.authorization.k8s.io"
    metadata = {"name": name, "namespace": namespace or ctx["k8s_namespace"]}
    subject = {
        "kind": "ServiceAccount",
        "name": name,
        "namespace": ctx["k8s_namespace"],
    }
    return [
        {
            "apiVersion": f"{group}/v1",
            "kind": "Role",
            "metadata": metadata,
            "rules": rules,
        },
        {
            "apiVersion": f"{group}/v1",
            "kind": "RoleBinding",
            "metadata": metadata,
            "roleRef": {"apiGroup": group, "kind": "Role", "name": name},
            "subjects": [subject],
        },
    ]


def _rule(group: str, resource: str, *verbs: str) -> Manifest:
    return {"apiGroups": [group], "resources": [resource], "verbs": list(verbs)}


def rbac(ctx: Context) -> list[Manifest]:
    pod_log = _rule("", "pods/log", "get")
    launch = _rule("", "pods", "create", "get", "list", "watch", "patch", "delete")
    volumes = _rule("longhorn.io", "volumes", "list")
    return [
        _account(ctx, "airflow-scheduler"),
        *_grant(
            ctx, "airflow-scheduler", [launch, pod_log, _rule("", "events", "list")]
        ),
        # The api-server reads a running task's log from its pod, since the log file
        # lives only there.
        _account(ctx, "airflow-api"),
        *_grant(ctx, "airflow-api", [_rule("", "pods", "get", "list"), pod_log]),
        # Task pods: no Kubernetes grant, and the pod template mounts no token.
        _account(ctx, "airflow-task", automount=False),
        _account(ctx, "airflow-longhorn-reader", automount=False),
        *_grant(ctx, "airflow-longhorn-reader", [volumes], namespace="longhorn-system"),
    ]
