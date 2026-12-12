"""The jobs sidecar's code and identity, and the CronJob that looks up the home addresses."""

from renderer.builders import workload
from renderer.builders.payload import repo_file, role_file
from renderer.builders.role import Context, Manifest

JOB_FILES = (
    "crowdsec_jobs.py",
    "remote_allowlist.py",
    "appsec_verify.py",
    "bouncer_prune.py",
    "home_allowlist.py",
    "home_ips_discover.py",
)

KUBECONFIG = """\
apiVersion: v1
kind: Config
clusters:
  - name: in-cluster
    cluster:
      server: https://kubernetes.default.svc
      certificate-authority: /var/run/crowdsec-jobs/ca.crt
users:
  - name: crowdsec-jobs
    user:
      tokenFile: /var/run/crowdsec-jobs/token
contexts:
  - name: crowdsec-jobs
    context:
      cluster: in-cluster
      user: crowdsec-jobs
      namespace: %s
current-context: crowdsec-jobs
"""


def _named(ctx: Context, kind: str, name: str) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": kind,
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
    }


def jobs_configmap(ctx: Context) -> list[Manifest]:
    """The `crowdsec-jobs` ConfigMap and its `crowdsec-jobs-lib` companion.

    `crowdsec-jobs` holds the scheduler, its jobs and kubectl's kubeconfig. Python puts the
    scheduler's own directory on sys.path, so the files sit flat at the mount.
    `crowdsec-jobs-lib` carries the check exporter, which the sidecar's projected volume
    mounts at `lib/check_exporter.py`, so the scheduler imports it as
    `from lib import check_exporter`, as a checkout does. The `crowdsec-home-ips` CronJob
    mounts two keys of `crowdsec-jobs` too: `home_ips_discover.py`, and
    `flux_job_connect.py` from the renderer's job files, which that module imports for
    every connection it opens.

    No secret goes in either, and the sidecar takes none from a Secret. A change here
    changes the role's render, so the shared rollout restart restarts the whole engine pod,
    LAPI included. That restart is the cost of every job edit.
    """
    code = {name: role_file(ctx, f"files/{name}") + "\n" for name in JOB_FILES}
    return [
        {
            **_named(ctx, "ConfigMap", "crowdsec-jobs"),
            "data": {
                "kubeconfig": KUBECONFIG % ctx["k8s_namespace"],
                **code,
                "flux_job_connect.py": repo_file(
                    ctx, "scripts/renderer/job_files/flux_job_connect.py"
                )
                + "\n",
            },
        },
        {
            **_named(ctx, "ConfigMap", "crowdsec-jobs-lib"),
            "data": {
                "check_exporter.py": repo_file(ctx, "scripts/lib/check_exporter.py")
                + "\n"
            },
        },
    ]


def jobs_rbac(ctx: Context) -> list[Manifest]:
    """The `crowdsec-jobs` sidecar's identity.

    The remote and the home allowlist call the Kubernetes API; the other two jobs run
    cscli alone. The rules follow the calls those scripts make:

        logs deploy/traefik -c access-log-rotate   get on deployments.apps, list on pods,
                                                   get on pods/log, in homelab
        get ingressroute -A                        get and list on ingressroutes.traefik.io,
                                                   cluster-wide
        get configmap crowdsec-home-ips            get on that one ConfigMap, in homelab

    The ClusterRole is cluster-wide because routes live in three namespaces. Narrowing the
    read to homelab would change which routers count as authelia-gated.

    `pods/log` cannot name the Traefik pod, whose name changes on every rollout, so the
    grant reads every homelab pod's log. That is why the token reaches the sidecar alone,
    through a projected volume, and never the engine container.
    tests/k8s/rbac/test_rbac_against_script.py runs each module's main with a recording
    runner and holds these rules to the calls it records.
    """
    namespace = ctx["k8s_namespace"]
    subject = [
        {"kind": "ServiceAccount", "name": "crowdsec-jobs", "namespace": namespace}
    ]
    return [
        {
            **_named(ctx, "ServiceAccount", "crowdsec-jobs"),
            "automountServiceAccountToken": False,
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {"name": "crowdsec-jobs", "namespace": namespace},
            "rules": [
                {"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["get"]},
                {"apiGroups": [""], "resources": ["pods"], "verbs": ["list"]},
                {"apiGroups": [""], "resources": ["pods/log"], "verbs": ["get"]},
                {
                    "apiGroups": [""],
                    "resources": ["configmaps"],
                    "verbs": ["get"],
                    "resourceNames": [ctx["crowdsec_k8s_home_ips_configmap"]],
                },
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": {"name": "crowdsec-jobs", "namespace": namespace},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": "crowdsec-jobs",
            },
            "subjects": subject,
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRole",
            "metadata": {"name": "crowdsec-jobs"},
            "rules": [
                {
                    "apiGroups": ["traefik.io"],
                    "resources": ["ingressroutes"],
                    "verbs": ["get", "list"],
                }
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRoleBinding",
            "metadata": {"name": "crowdsec-jobs"},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "ClusterRole",
                "name": "crowdsec-jobs",
            },
            "subjects": subject,
        },
    ]


def home_ips_configmap(ctx: Context) -> Manifest:
    """The home addresses the `crowdsec-home-ips` CronJob looks up.

    The crowdsec-jobs sidecar's home allowlist reads it (files/home_ips_discover.py,
    files/home_allowlist.py).
    """
    # DECIDED: rendered with no `data` keys, so each field has one writer. The object must
    # exist before the first run, because RBAC cannot narrow `create` by name and the
    # CronJob's Role grants `patch` on this one name only. With no `data` in the render,
    # Ansible's client-side apply records none in its last-applied annotation, and a later
    # Flux server-side apply owns none, so neither removes or reverts a field the CronJob
    # wrote.
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": ctx["crowdsec_k8s_home_ips_configmap"],
            "namespace": ctx["k8s_namespace"],
        },
    }


def home_ips_rbac(ctx: Context) -> list[Manifest]:
    """The CronJob's identity: `patch` on its one ConfigMap and nothing else.

    The job writes that ConfigMap with a JSON merge patch and makes no other API call
    (files/home_ips_discover.py), so it needs no `get`.
    tests/k8s/rbac/test_rbac_against_rest_script.py runs the module's main with a recording
    client and holds this Role to the calls it records.
    """
    namespace = ctx["k8s_namespace"]
    return [
        _named(ctx, "ServiceAccount", "crowdsec-home-ips"),
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {"name": "crowdsec-home-ips", "namespace": namespace},
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["configmaps"],
                    "verbs": ["patch"],
                    "resourceNames": [ctx["crowdsec_k8s_home_ips_configmap"]],
                }
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": {"name": "crowdsec-home-ips", "namespace": namespace},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": "crowdsec-home-ips",
            },
            "subjects": [
                {
                    "kind": "ServiceAccount",
                    "name": "crowdsec-home-ips",
                    "namespace": namespace,
                }
            ],
        },
    ]


def home_ips_cronjob(ctx: Context) -> Manifest:
    """The `crowdsec-home-ips` CronJob, which looks the home addresses up on daniel-box.

    It runs on the host network: the pod network is IPv4-only and the /64 is visible only
    in the host's namespace (`/proc/net/if_inet6`). The namespace's baseline pod-security
    label warns on apply; nothing refuses it. The pod leaves from the node's address,
    outside NetworkPolicy selection, so it needs no `netpol_from` grant.
    `ClusterFirstWithHostNet` keeps `kubernetes.default.svc` resolvable. Its code is the
    crowdsec-jobs ConfigMap; `items` mounts only the two files this job runs.
    """
    period = ctx["crowdsec_k8s_home_ips_period_minutes"]
    labels = {"app": "crowdsec-home-ips"}
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {"name": "crowdsec-home-ips", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "schedule": f"*/{period} * * * *",
            "timeZone": "Etc/UTC",
            "concurrencyPolicy": "Forbid",
            # A missed run is not made up: the next one looks the addresses up again.
            "startingDeadlineSeconds": period * 60,
            "successfulJobsHistoryLimit": 1,
            "failedJobsHistoryLimit": 2,
            "jobTemplate": {
                "metadata": {"labels": labels},
                "spec": {
                    "activeDeadlineSeconds": ctx[
                        "crowdsec_k8s_home_ips_deadline_seconds"
                    ],
                    "ttlSecondsAfterFinished": ctx[
                        "crowdsec_k8s_home_ips_job_ttl_seconds"
                    ],
                    # No retry: the next run is one period away, and the sidecar pages a
                    # stale lookup.
                    "backoffLimit": 0,
                    "template": {
                        "metadata": {
                            "labels": {
                                **labels,
                                # Inert on the host network, but every pod of a fenced
                                # role carries it (test_netpol_baseline_labels.py).
                                "netpol-baseline": "enforced",
                            }
                        },
                        "spec": home_ips_pod(ctx),
                    },
                },
            },
        },
    }


def home_ips_pod(ctx: Context) -> Manifest:
    return {
        "restartPolicy": "Never",
        "enableServiceLinks": False,
        "hostNetwork": True,
        "dnsPolicy": "ClusterFirstWithHostNet",
        "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
        "serviceAccountName": "crowdsec-home-ips",
        "automountServiceAccountToken": True,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": 65534,
            "runAsGroup": 65534,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "priorityClassName": "homelab-best-effort",
        "containers": [
            {
                "name": "crowdsec-home-ips",
                "image": ctx["crowdsec_k8s_jobs_image"],
                "imagePullPolicy": "IfNotPresent",
                "command": ["python3", "/jobs/home_ips_discover.py"],
                "env": [
                    {"name": "HOME_IPS_NAMESPACE", "value": ctx["k8s_namespace"]},
                    {
                        "name": "HOME_IPS_CONFIGMAP",
                        "value": ctx["crowdsec_k8s_home_ips_configmap"],
                    },
                    {
                        "name": "WAN_PROBE_URLS",
                        "value": " ".join(ctx["wan_probe_urls"]),
                    },
                    # The API server's CA, which the automounted token volume carries.
                    {
                        "name": "SSL_CERT_FILE",
                        "value": "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt",
                    },
                    # The ConfigMap mount is read-only, so Python cannot write __pycache__
                    # there.
                    {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
                ],
                "securityContext": workload.hardened_security_context(),
                "volumeMounts": [
                    {
                        "name": "crowdsec-home-ips-code",
                        "mountPath": "/jobs",
                        "readOnly": True,
                    }
                ],
                "resources": workload.container_resources(
                    cpu_limit="100m",
                    mem_limit="64Mi",
                    cpu_request="10m",
                    mem_request="32Mi",
                ),
            }
        ],
        "volumes": [
            {
                "name": "crowdsec-home-ips-code",
                "configMap": {
                    "name": "crowdsec-jobs",
                    "items": [
                        {
                            "key": "home_ips_discover.py",
                            "path": "home_ips_discover.py",
                        },
                        {"key": "flux_job_connect.py", "path": "flux_job_connect.py"},
                    ],
                },
            }
        ],
    }
