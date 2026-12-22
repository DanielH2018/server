"""n8n's manifests: n8n, its task runners, the nightly workflow export and the broker fence.

`verify(ctx)` writes the Job Flux runs in `n8n-verify`, which proves the fence holds.
"""

from renderer.builders import edge, workload
from renderer.builders.payload import role_file
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest8 import digest8
from renderer.renderer_lib.digest_job import digest_job, verify_sa

VERIFY_SA = "n8n-verify"

RUNNER_TOKEN = {
    "name": "N8N_RUNNERS_AUTH_TOKEN",
    "valueFrom": {"secretKeyRef": {"name": "n8n", "key": "N8N_RUNNERS_AUTH_TOKEN"}},
}

# The CLI never opens the live database: a second n8n process on it could take its locks or
# run migrations against it. n8n-data mounts read-only, and the script copies
# database.sqlite and its -wal twice, uses the copy only once both passes match byte for
# byte, and points the CLI at it through N8N_USER_FOLDER. The -shm index is left behind;
# SQLite rebuilds it from the -wal. The `config` file, which holds the encryption key, is
# not copied: exporting workflows decrypts nothing.
# The command runs `export:workflow` and never `export:credentials`. It exports to a fresh
# directory and replaces the last export only on success, so a deleted workflow's file does
# not linger and a failed run keeps the previous export. The CLI's stdout carries workflow
# names and webhook paths, so the run logs only the file count.
EXPORT_SCRIPT = """\
rm -rf /tmp/n8n-home /tmp/n8n-check /export/workflows.next
mkdir -p /tmp/n8n-home/.n8n /tmp/n8n-check /export/workflows.next
for attempt in 1 2 3 4 5 6; do
  rm -f /tmp/n8n-home/.n8n/database.sqlite* /tmp/n8n-check/database.sqlite*
  cp /n8n-data/database.sqlite* /tmp/n8n-home/.n8n/
  cp /n8n-data/database.sqlite* /tmp/n8n-check/
  rm -f /tmp/n8n-home/.n8n/database.sqlite-shm /tmp/n8n-check/database.sqlite-shm
  diff -r /tmp/n8n-home/.n8n /tmp/n8n-check >/dev/null && break
  sleep 10
done
diff -r /tmp/n8n-home/.n8n /tmp/n8n-check >/dev/null
rm -rf /tmp/n8n-check
n8n export:workflow --all --pretty --separate --output=/export/workflows.next/ >/dev/null
rm -rf /export/workflows
mv /export/workflows.next /export/workflows
printf 'n8n-export: workflow files written: '
ls /export/workflows | wc -l
"""


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    entry = ctx["container_item"]
    return {
        "cronjob-export.yaml": [export_cronjob(ctx)],
        "deployment-runners.yaml": [runners_deployment(ctx)],
        "networkpolicy-runners.yaml": [
            edge.internet_only_egress(
                ctx, "n8n-runners", {"n8n": ctx["n8n_k8s_broker_port"]}
            )
        ],
        "deployment.yaml": [deployment(ctx)],
        # The entry's `bridge_bypass_prefixes` gives /webhook/ its public route with no
        # Authelia. DECIDED: the UI keeps its public name despite near-zero traffic, by
        # operator ruling 2026-11-15.
        # No n8n-monitoring route: /api/v1 is read-write, so X-N8N-API-KEY would be the only
        # gate.
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "networkpolicy.yaml": [networkpolicy(ctx)],
        # ONE Service with both ports so runners keep http://n8n:5679; a second Service would
        # not isolate (any pod can dial a ClusterIP), the NetworkPolicy does.
        "service.yaml": [
            edge.service(
                ctx,
                "n8n",
                entry["port"],
                extra_ports=[{"name": "broker", "port": ctx["n8n_k8s_broker_port"]}],
            )
        ],
    }


def _env(values: dict[str, str]) -> list[Manifest]:
    return [{"name": name, "value": value} for name, value in values.items()]


def networkpolicy(ctx: Context) -> Manifest:
    """The fence on the n8n pod's two ports.

    The broker binds 0.0.0.0:5679, and a client holding N8N_RUNNERS_AUTH_TOKEN can register a
    runner, which is arbitrary code. The policy narrows that port to the runners pod.
    """

    def peers(*apps: str) -> list[Manifest]:
        return [{"podSelector": {"matchLabels": {"app": app}}} for app in apps]

    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "n8n-broker", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "podSelector": {"matchLabels": {"app": "n8n"}},
            "policyTypes": ["Ingress"],
            "ingress": [
                # The web port: traefik and monitor-bridge only. A rule with no `from:`
                # would admit every pod; probes need no rule.
                {
                    "from": peers("traefik", "monitor-bridge"),
                    "ports": [
                        {"protocol": "TCP", "port": ctx["container_item"]["port"]}
                    ],
                },
                {
                    "from": peers("n8n-runners"),
                    "ports": [{"protocol": "TCP", "port": ctx["n8n_k8s_broker_port"]}],
                },
            ],
        },
    }


def deployment(ctx: Context) -> Manifest:
    entry = ctx["container_item"]
    port = entry["port"]
    host = f"{entry.get('hostname', entry['name'])}.{ctx['domain']}"
    health = {"path": "/healthz", "port": port}
    env = _env(
        {
            "TZ": ctx["tz"],
            "GENERIC_TIMEZONE": ctx["tz"],
            "NODE_ENV": "production",
            # N8N_WEBHOOK_URL must be the hostname webhook callers use: a wrong value goes
            # ready but registers webhooks against a name nobody calls.
            # N8N_WEBHOOK_URL, not WEBHOOK_URL; it does not expose /webhook-test/, which
            # Traefik keeps off the public edge.
            "N8N_HOST": host,
            "N8N_WEBHOOK_URL": f"https://{host}/",
            "N8N_PORT": str(port),
            "N8N_PROTOCOL": "https",
            # DECIDED: 2 hops, and it must not drop to 1. Getting this wrong does not break
            # routing; it makes n8n attribute every request to the wrong client IP, which is
            # what its login throttling and audit log key on. The two hops on a public
            # request are Cloudflare and the cluster Traefik. Cloudflare's ranges sit in
            # `forwardedHeaders.trustedIPs` on both entrypoints (see the traefik role's
            # cloudflare-ip-drift.sh.j2), so it is a trusted proxy that sets
            # X-Forwarded-For and counts.
            "N8N_PROXY_HOPS": "2",
            "N8N_ENFORCE_SETTINGS_FILE_PERMISSIONS": "true",
            # N8N_TEMPLATES_ENABLED=false removes the editor's workflow-templates panel; set
            # it back to "true" to restore it.
            "N8N_DIAGNOSTICS_ENABLED": "false",
            "N8N_VERSION_NOTIFICATIONS_ENABLED": "false",
            "N8N_TEMPLATES_ENABLED": "false",
            "N8N_HIRING_BANNER_ENABLED": "false",
            # Community node packages, installed from the editor's Settings → Community
            # nodes panel. n8n's default is DISABLED.
            #
            # The install path is PVC state, not image state: n8n npm-installs each package
            # under `$N8N_USER_FOLDER/.n8n/nodes`, N8N_USER_FOLDER is unset fleet-wide, so
            # the path is /home/node/.n8n/nodes, a child of the n8n-data PVC mounted below.
            # The `.cache` emptyDir shadows only /home/node/.n8n/.cache, never `nodes`. So
            # an installed package survives a pod restart and an image rebuild, and NOTHING
            # in this repo records which packages are installed. See this role's CLAUDE.md.
            "N8N_COMMUNITY_PACKAGES_ENABLED": "true",
            # Held at "true": installed packages cannot be enumerated, so tightening has an
            # unmeasurable blast radius.
            "N8N_UNVERIFIED_PACKAGES_ENABLED": "true",
            # N8N_REINSTALL_MISSING_PACKAGES makes n8n npm-install, at boot, any package the
            # database records but /home/node/.n8n/nodes lacks. Held at upstream's default
            # of false: on this deployment `nodes/` and `database.sqlite` are BOTH children
            # of the n8n-data PVC, so a fresh or restored claim moves them together and the
            # rows-without-files state this flag repairs does not arise. Enabling it would
            # put an npm registry fetch on the startup path for no case that can occur here.
            "N8N_REINSTALL_MISSING_PACKAGES": "false",
            # N8N_COMMUNITY_PACKAGES_ALLOW_TOOL_USAGE is not set: the variable does not
            # exist at 2.38.5, so it would be an inert line.
            # N8N_RUNNERS_ENABLED is not set: no longer needed.
            "NODE_RUNNERS_ENABLED": "true",
            "N8N_RUNNERS_MODE": "external",
            # The broker binds all interfaces; `networkpolicy` narrows it to the runners
            # pod, and the token is the second layer.
            "N8N_RUNNERS_BROKER_LISTEN_ADDRESS": "0.0.0.0",
            "N8N_NATIVE_PYTHON_RUNNER": "true",
            "N8N_RUNNERS_TASK_REQUEST_TIMEOUT": "300",
            # Three defaults n8n 2.41.6 logs as shrinking in a future version, pinned at the
            # upstream defaults of 2.41.6, except the task timeout, which is lowered on
            # purpose. Unset, a Renovate digest bump would cut them silently. Defaults read
            # from packages/@n8n/config/src/configs/{runners,compression}.config.ts at
            # `n8n@2.41.6`.
            #
            # DECIDED: 60 s, the same value `runners_deployment` gives the runners. Two
            # timeouts apply: this one is the BROKER's limit (upstream default 300 s,
            # dropping to 60), and the runner aborts a task at its own. The operator chose
            # 60 because the runners pod executes arbitrary workflow code, and a short task
            # limit backs up its resource cap as the DoS guard.
            # To let Code nodes run longer, raise BOTH, or the lower one still wins.
            "N8N_RUNNERS_TASK_TIMEOUT": "60",
            "N8N_COMPRESSION_NODE_MAX_DECOMPRESSED_SIZE_BYTES": "2147483648",
            "N8N_COMPRESSION_NODE_MAX_ZIP_ENTRIES": "5000",
            # Keeps database.sqlite small (execution history once reached 840M, and its
            # daily page churn drove B2 billable growth). The Kopia backup only needs
            # workflows and credentials, so successful-run data is not saved at all (the
            # operator never reads it; errors still are), the rest is pruned after 3 days,
            # and the DB is compacted on startup so the space returns to the filesystem. At
            # 168h with save-all the post-vacuum DB was still 214M.
            "EXECUTIONS_DATA_SAVE_ON_SUCCESS": "none",
            "EXECUTIONS_DATA_PRUNE": "true",
            "EXECUTIONS_DATA_MAX_AGE": "72",
            # Failed executions keep full data, so a failure loop is bounded by count before
            # age.
            "EXECUTIONS_DATA_PRUNE_MAX_COUNT": "5000",
            "DB_SQLITE_VACUUM_ON_STARTUP": "true",
        }
    )
    container = {
        "name": "n8n",
        "image": workload.built_image(ctx, "n8n"),
        "imagePullPolicy": "IfNotPresent",
        "ports": [
            {"containerPort": port},
            {"containerPort": ctx["n8n_k8s_broker_port"]},
        ],
        # Explicit uid pins the image's `USER node`, a name the kubelet refuses under
        # runAsNonRoot; drop ALL since the tree is uid 1000.
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=1000
        ),
        "env": [*env, RUNNER_TOKEN],
        "volumeMounts": [
            # The image ships nothing in /home/node but .n8n. The emptyDir under it takes
            # npm's cache for community-node installs and anything else written to $HOME.
            {"name": "n8n-home", "mountPath": "/home/node"},
            # A disk emptyDir: VACUUM_ON_STARTUP's temp copy of the database lands in /tmp,
            # and a Memory medium would charge it to the memory limit.
            {"name": "n8n-tmp", "mountPath": "/tmp"},
            {"name": "n8n-data", "mountPath": "/home/node/.n8n"},
            {"name": "n8n-files", "mountPath": "/files"},
            # n8n's .cache is re-derived (kopia's .cache/ rule).
            {"name": "n8n-cache", "mountPath": "/home/node/.n8n/.cache"},
        ],
        "readinessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 30,
            "periodSeconds": 10,
        },
        # Generous initialDelay: VACUUM_ON_STARTUP rewrites the database, and killing it
        # mid-vacuum can leave a file a restart does not fix.
        "livenessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 120,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["n8n_k8s_cpu_limit"],
            mem_limit=ctx["n8n_k8s_mem_limit"],
            cpu_request=ctx["n8n_k8s_cpu_request"],
            mem_request=ctx["n8n_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "n8n", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # Recreate: an RWO volume deadlocks a rolling update, and two n8n processes on
            # one SQLite file corrupt it.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "n8n"}},
            "template": {
                "metadata": {
                    "labels": {
                        "app": "n8n",
                        # Exempt here, not on the runners: n8n-broker selects `app: n8n`
                        # only, so the baseline is the only fence on the runners.
                        "netpol-baseline-exempt": "true",
                    }
                },
                "spec": {
                    **workload.pod_shell("homelab-best-effort"),
                    # Prefers daniel-box: CPU-bound workflow execution, and daniel-box has
                    # 16 threads to daniel-server's 8.
                    **workload.node_affinity_preference(ctx["k8s_primary_node"]),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "n8n-data",
                            "persistentVolumeClaim": {
                                "claimName": ctx["n8n_k8s_claim"]
                            },
                        },
                        {
                            "name": "n8n-files",
                            "persistentVolumeClaim": {
                                "claimName": ctx["n8n_k8s_files_claim"]
                            },
                        },
                        {"name": "n8n-cache", "emptyDir": {}},
                        {"name": "n8n-home", "emptyDir": {}},
                        {"name": "n8n-tmp", "emptyDir": {}},
                    ],
                },
            },
        },
    }


def runners_deployment(ctx: Context) -> Manifest:
    broker_port = ctx["n8n_k8s_broker_port"]
    # Gate on the SERVICE (no endpoints until ready), on the broker port so it also proves
    # the NetworkPolicy admits this pod.
    wait_for_broker = {
        "name": "wait-for-broker",
        "image": ctx["n8n_k8s_wait_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["sh", "-c", f"until nc -z n8n {broker_port}; do sleep 5; done"],
        "securityContext": workload.hardened_security_context(),
        "resources": workload.container_resources(
            cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }
    container = {
        "name": "n8n-runners",
        "image": workload.built_image(ctx, "n8n-runners"),
        "imagePullPolicy": "IfNotPresent",
        # Pinned uid: the image's `USER runner` could move to 0 on a rebuild, and this
        # workload runs arbitrary workflow code.
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=1000
        ),
        # /home/runner is each runner's workdir in n8n-task-runners.json, and Code nodes
        # write there or to /tmp. The image ships both empty.
        "volumeMounts": [
            {"name": "runners-home", "mountPath": "/home/runner"},
            {"name": "runners-tmp", "mountPath": "/tmp"},
        ],
        "env": [
            {
                "name": "N8N_RUNNERS_TASK_BROKER_URI",
                "value": f"http://n8n:{broker_port}",
            },
            RUNNER_TOKEN,
            # Launcher defaults; `allowed-env` passes only what is set in the launcher's
            # environment.
            # 60 s is the Code-node limit and must match the n8n Deployment's
            # N8N_RUNNERS_TASK_TIMEOUT, since the runner aborts at its own timeout.
            {"name": "N8N_RUNNERS_TASK_TIMEOUT", "value": "60"},
            {"name": "N8N_RUNNERS_AUTO_SHUTDOWN_TIMEOUT", "value": "15"},
        ],
        # No HTTP endpoint to probe: exec probe on the launcher process.
        "livenessProbe": {
            "exec": {"command": ["pgrep", "-f", "task-runner-launcher"]},
            "initialDelaySeconds": 30,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["n8n_k8s_cpu_limit"],
            mem_limit=ctx["n8n_k8s_mem_limit"],
            cpu_request=ctx["n8n_k8s_cpu_request"],
            mem_request=ctx["n8n_k8s_runners_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "n8n-runners", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "n8n-runners"}},
            "template": {
                "metadata": {
                    "labels": {"app": "n8n-runners", "netpol-baseline": "enforced"}
                },
                "spec": {
                    **workload.pod_shell("homelab-best-effort"),
                    "initContainers": [wait_for_broker],
                    # Prefers daniel-box: CPU-bound workflow execution, and daniel-box has
                    # 16 threads to daniel-server's 8.
                    **workload.node_affinity_preference(ctx["k8s_primary_node"]),
                    "containers": [container],
                    "volumes": [
                        {"name": "runners-home", "emptyDir": {}},
                        {"name": "runners-tmp", "emptyDir": {}},
                    ],
                },
            },
        },
    }


def export_cronjob(ctx: Context) -> Manifest:
    """The nightly export of every workflow to the `n8n-export` claim, credentials excluded."""
    container = {
        "name": "export",
        "image": workload.built_image(ctx, "n8n"),
        "imagePullPolicy": "IfNotPresent",
        "command": ["/bin/sh", "-euc", EXPORT_SCRIPT],
        "env": _env(
            {
                "TZ": ctx["tz"],
                "GENERIC_TIMEZONE": ctx["tz"],
                "N8N_DIAGNOSTICS_ENABLED": "false",
                "N8N_VERSION_NOTIFICATIONS_ENABLED": "false",
                "N8N_ENFORCE_SETTINGS_FILE_PERMISSIONS": "true",
                "N8N_USER_FOLDER": "/tmp/n8n-home",
            }
        ),
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=1000
        ),
        "volumeMounts": [
            {"name": "n8n-data", "mountPath": "/n8n-data", "readOnly": True},
            {"name": "n8n-export", "mountPath": "/export"},
            {"name": "n8n-export-tmp", "mountPath": "/tmp"},
        ],
        "resources": workload.container_resources(
            cpu_limit="1", mem_limit="1024Mi", cpu_request="50m", mem_request="256Mi"
        ),
    }
    pod = {
        "restartPolicy": "Never",
        "enableServiceLinks": False,
        "automountServiceAccountToken": False,
        "priorityClassName": "homelab-best-effort",
        # fsGroup makes the fresh n8n-export claim writable by uid 1000; kubelet skips it on
        # the read-only n8n-data volume.
        "securityContext": {
            "runAsUser": 1000,
            "runAsGroup": 1000,
            "fsGroup": 1000,
            "fsGroupChangePolicy": "OnRootMismatch",
        },
        # n8n-data is ReadWriteOnce, so the export runs on the node that has it attached.
        "affinity": {
            "podAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "labelSelector": {"matchLabels": {"app": "n8n"}},
                        "topologyKey": "kubernetes.io/hostname",
                    }
                ]
            }
        },
        "containers": [container],
        "volumes": [
            {
                "name": "n8n-data",
                "persistentVolumeClaim": {
                    "claimName": ctx["n8n_k8s_claim"],
                    "readOnly": True,
                },
            },
            {"name": "n8n-export-tmp", "emptyDir": {}},
            {
                "name": "n8n-export",
                "persistentVolumeClaim": {"claimName": ctx["n8n_k8s_export_claim"]},
            },
        ],
    }
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {"name": "n8n-export", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "schedule": ctx["n8n_k8s_export_schedule"],
            "timeZone": "Etc/UTC",
            "concurrencyPolicy": "Forbid",
            "startingDeadlineSeconds": 3600,
            "successfulJobsHistoryLimit": 1,
            "failedJobsHistoryLimit": 2,
            "jobTemplate": {
                "spec": {
                    "backoffLimit": 1,
                    "activeDeadlineSeconds": ctx["n8n_k8s_export_deadline_seconds"],
                    "ttlSecondsAfterFinished": ctx["n8n_k8s_export_job_ttl_seconds"],
                    "template": {
                        "metadata": {
                            # `n8n-export`, never `n8n`: the Service, the n8n-broker policy
                            # and this pod's own podAffinity all select `app: n8n`.
                            "labels": {
                                "app": "n8n-export",
                                "netpol-baseline": "enforced",
                            }
                        },
                        "spec": pod,
                    },
                }
            },
        },
    }


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """The verify Job of `n8n-verify`, which Flux applies once `n8n` is Ready."""
    return {
        "job.yaml": verify_job(ctx),
        # No Role: the Job dials traefik and n8n over the pod network and execs into no pod.
        "rbac.yaml": [verify_sa(ctx, VERIFY_SA)],
    }


def verify_job(ctx: Context) -> list[Manifest]:
    """The Job that proves `n8n-broker` refuses an unlisted pod on both of n8n's ports.

    DECIDED: the spec embeds a digest of n8n's rendered NetworkPolicy and Deployment, not only
    the Deployment as sonarr's does. The policy is what this Job tests, so a change that only
    edits `networkpolicy` must rename the Job and make Flux run it again. The Deployment is in
    the digest because a roll replaces the pod the policy selects.

    The caller census (`docs/deploy/flux-deploy-plane.md`, *The Job census*, Fences). The pod is
    `app: n8n-verify` in `k8s_namespace`, and it dials four ports and execs into nothing:
      - traefik:80, the control. netpol-baseline's `builder.py:traefik` admits its
        pod port 8000 with no `from:`, so any pod reaches it, and no peer is added;
      - traefik:443, because :80 answers with a redirect to `https://traefik/` and urllib
        follows it. The same policy admits pod port 8443 from `k3s_pod_cidr`, one of
        `netpol_baseline_traefik_https_sources`. If that admission went, the redirect's
        connect would be refused and the control would fail, so the Job fails closed;
      - n8n:<web port> and n8n:<broker port>. `n8n-broker` must REFUSE this pod on both, so
        no peer is added there either: admitting `n8n-verify` would open the hole the Job
        proves closed. k8s/roles/n8n/tests/test_n8n_verify.py fails if either port admits
        the label.
    """
    script = "n8n_verify.py"
    namespace = ctx["k8s_namespace"]
    n8n_host = f"{ctx['container_item']['name']}.{namespace}.svc.cluster.local"
    return digest_job(
        ctx,
        VERIFY_SA,
        script,
        role_file(ctx, f"files/{script}", rstrip=False),
        # No retry: a flaky check fails rather than passing on a second try.
        {"backoffLimit": 0, "activeDeadlineSeconds": 180},
        _env(
            {
                "CONTROL_URL": f"http://traefik.{namespace}.svc.cluster.local:80/",
                "N8N_WEB_URL": f"http://{n8n_host}:{ctx['container_item']['port']}/",
                "N8N_BROKER_URL": f"http://{n8n_host}:{ctx['n8n_k8s_broker_port']}/",
                "N8N_RENDER_DIGEST8": digest8([networkpolicy(ctx), deployment(ctx)]),
            }
        ),
        verify_legs=True,
    )
