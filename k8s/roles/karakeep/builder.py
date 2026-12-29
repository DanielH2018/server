"""karakeep's manifests: the app, its headless Chrome, its search index, the time-tagger and the archive pruner."""

from renderer.builders import edge, workload
from renderer.builders.payload import role_file, role_scripts
from renderer.builders.role import Context, Manifest

CHROME_PORT = 9222
MEILI_PORT = 7700
ROLLOUT_TIMEOUT = "1200s"

# Needs unsafe-inline and unsafe-eval, so it blocks external loads, not inline injection.
PAGE_POLICY = {
    "default-src": "'self'",
    "base-uri": "'self'",
    "object-src": "'none'",
    "script-src": "'self' 'unsafe-inline' 'unsafe-eval'",
    "style-src": "'self' 'unsafe-inline'",
    "img-src": "'self' data: blob: https:",
    "font-src": "'self' data:",
    "connect-src": "'self'",
    "media-src": "'self' data: blob:",
    "frame-src": "'self' blob:",
    "worker-src": "'self' blob:",
    "manifest-src": "'self'",
    "frame-ancestors": "'self'",
    "form-action": "'self'",
}
# A stored file is a document to look at, so it runs no script. The policy sets no `sandbox`,
# which upstream issues tie to blank PDF and video views.
ASSET_POLICY = PAGE_POLICY | {
    "script-src": "'none'",
    "connect-src": "'none'",
    "form-action": "'none'",
}


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    port = ctx["container_item"]["port"]
    return {
        "configmap.yaml": configmaps(ctx),
        "cronjob-archive-pruner.yaml": [archive_pruner_cronjob(ctx)],
        "deployment-chrome.yaml": [chrome_deployment(ctx)],
        "deployment-meilisearch.yaml": [meilisearch_deployment(ctx)],
        "deployment-time-tagger.yaml": [time_tagger_deployment(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": [
            *edge.default_ingressroutes(ctx, extra_middlewares=["csp-karakeep"]),
            # Homepage's karakeep widget is a session-less API-key caller, so it reaches the
            # app through this ClientIP-gated route. The pod CIDR admits homepage in-cluster.
            # The prefix is the one path the widget reads.
            edge.monitoring_route(
                ctx,
                "/api/v1/users/me/stats",
                client_cidrs=[ctx["k3s_pod_cidr"]],
            ),
            assets_route(ctx),
        ],
        "middleware.yaml": [
            csp_middleware(ctx, "csp-karakeep", PAGE_POLICY),
            csp_middleware(ctx, "csp-karakeep-assets", ASSET_POLICY),
        ],
        # Each fence ships with this role, because the app's `wait-for-deps` init container
        # retries both backends in an unbounded loop and never leaves Init without them.
        #
        # Chrome renders attacker-supplied pages and is exempt from the baseline, so its
        # fence is the pod's whole policy: karakeep on 9222, and no traefik, prometheus or
        # node bridge on any port.
        "networkpolicy-chrome.yaml": [
            fence(ctx, "karakeep-chrome"),
            # It opens whatever page a bookmark names.
            edge.egress(ctx, "karakeep-chrome"),
        ],
        "networkpolicy-egress.yaml": [
            edge.egress(
                ctx,
                "karakeep",
                [
                    edge.app_rule("karakeep-chrome", CHROME_PORT),
                    edge.app_rule("karakeep-meilisearch", MEILI_PORT),
                ],
            )
        ],
        "networkpolicy-meilisearch.yaml": [fence(ctx, "karakeep-meilisearch")],
        # The names are load-bearing: karakeep dials each by name, and a mismatch fails
        # only at the first search or snapshot.
        "service.yaml": [
            edge.service(ctx, "karakeep", port),
            edge.service(ctx, "karakeep-chrome", CHROME_PORT),
            edge.service(ctx, "karakeep-meilisearch", MEILI_PORT),
        ],
    }


def fence(ctx: Context, app: str) -> Manifest:
    """The caller fence of `app`, from its `netpol_fences` item on the role's entry.

    The item's `role_owned: true` keeps netpol-baseline from rendering a second copy.

    Raises:
        StopIteration: The entry has no item for `app`, so the render fails and no pod
            ships without its policy.
    """
    item = next(f for f in ctx["container_item"]["netpol_fences"] if f["app"] == app)
    return edge.networkpolicy(ctx, item["app"], item["port"], item["from"])


def configmaps(ctx: Context) -> list[Manifest]:
    namespace = ctx["k8s_namespace"]
    return [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "karakeep-time-tagger", "namespace": namespace},
            # Vendored, because a render runs on a machine that never deployed. A test
            # pins the sha256.
            "data": {
                "karakeep-time-tagger.py": role_file(
                    ctx, "files/karakeep-time-tagger.py"
                )
                + "\n"
            },
        },
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "karakeep-archive-pruner", "namespace": namespace},
            "data": role_scripts(ctx, "files/karakeep_archive_pruner.py"),
        },
    ]


def assets_route(ctx: Context) -> Manifest:
    """The `.local.` route to the stored files, which gives them `ASSET_POLICY`.

    It differs from the app's `.local.` route in that policy alone. Its priority beats that
    route's, which is the length of its rule.
    """
    entry = ctx["container_item"]
    host = f"{entry['hostname']}.local.{ctx['domain']}"
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "IngressRoute",
        "metadata": {"name": "karakeep-assets", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "entryPoints": ["https"],
            "routes": [
                {
                    "kind": "Rule",
                    "match": f"Host(`{host}`) && PathPrefix(`/api/assets`)",
                    "priority": 100,
                    "middlewares": [
                        {"name": "rate-limit"},
                        {"name": "authelia"},
                        {"name": "csp-karakeep-assets"},
                    ],
                    "services": [{"name": "karakeep", "port": entry["port"]}],
                }
            ],
            "tls": edge.route_tls(ctx, "modern"),
        },
    }


def csp_middleware(ctx: Context, name: str, policy: dict[str, str]) -> Manifest:
    """A Middleware that sets `policy` as the response's Content-Security-Policy."""
    header = "; ".join(f"{directive} {value}" for directive, value in policy.items())
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "Middleware",
        # Per-role because Traefik's allowCrossNamespace is off.
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "spec": {
            "headers": {"customResponseHeaders": {"Content-Security-Policy": header}}
        },
    }


def _secret_env(name: str, key: str | None = None) -> Manifest:
    """An env variable read from the role's `karakeep` Secret, whose key is `name` by default."""
    return {
        "name": name,
        "valueFrom": {"secretKeyRef": {"name": "karakeep", "key": key or name}},
    }


def _resources(ctx: Context, part: str) -> Manifest:
    """The resources of one container, from the `karakeep_k8s_<part>*` defaults."""
    return workload.container_resources(
        *(
            ctx[f"karakeep_k8s_{part}{quantity}"]
            for quantity in ("cpu_limit", "mem_limit", "cpu_request", "mem_request")
        )
    )


def _http_probes(get: Manifest, ready_after: int, live_after: int) -> Manifest:
    """A container's readiness and liveness probes, both an HTTP GET of `get`."""
    return {
        "readinessProbe": {
            "httpGet": get,
            "initialDelaySeconds": ready_after,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": get,
            "initialDelaySeconds": live_after,
            "periodSeconds": 30,
        },
    }


def _wait_container(ctx: Context, name: str, script: str) -> Manifest:
    """An init container that runs the Python `script`, which returns once its targets listen."""
    return {
        "name": name,
        # The time-tagger's image: the only one this role has with a python3 and no s6 init.
        "image": workload.built_image(ctx, "karakeep"),
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "-c", script],
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=1000, run_as_group=1000
        ),
        "resources": workload.container_resources(
            cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }


def _deployment(
    ctx: Context,
    name: str,
    strategy: str,
    labels: Manifest,
    container: Manifest,
    volumes: list[Manifest],
    init: Manifest | None = None,
) -> Manifest:
    """One of the role's four Deployments, each a single container on daniel-server."""
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell(strategy),
            "progressDeadlineSeconds": int(ROLLOUT_TIMEOUT.removesuffix("s")),
            "replicas": 1,
            "selector": {"matchLabels": {"app": name}},
            "template": {
                "metadata": {"labels": {"app": name, **labels}},
                "spec": {
                    **workload.pod_shell("homelab-standard"),
                    **({"initContainers": [init]} if init else {}),
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                    "volumes": volumes,
                },
            },
        },
    }


def archive_pruner_cronjob(ctx: Context) -> Manifest:
    command = [
        "python3",
        "/script/karakeep_archive_pruner.py",
        f"--screenshot-days={ctx['karakeep_k8s_pruner_screenshot_days']}",
        f"--delete-days={ctx['karakeep_k8s_pruner_delete_days']}",
        f"--max-deletes={ctx['karakeep_k8s_pruner_max_deletes']}",
        f"--connect-budget-seconds={ctx['karakeep_k8s_pruner_connect_budget_seconds']}",
        *(f"--auto-tag={tag}" for tag in ctx["karakeep_k8s_pruner_auto_tags"]),
        # Without --apply a run only logs, so each gate run is a dry-run report.
        *(["--apply"] if ctx["karakeep_k8s_pruner_apply"] else []),
    ]
    container = {
        "name": "archive-pruner",
        # A stdlib-only script: nothing installs at start, so the root filesystem stays
        # read-only.
        "image": workload.built_image(ctx, "karakeep"),
        "imagePullPolicy": "IfNotPresent",
        "command": command,
        "env": [
            {
                "name": "KARAKEEP_API_URL",
                "value": f"http://karakeep:{ctx['container_item']['port']}/api/v1",
            },
            _secret_env("KARAKEEP_API_KEY", "KARAKEEP_PYTHON_API_KEY"),
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
        ],
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=1000, run_as_group=1000
        ),
        "volumeMounts": [
            {"name": "archive-pruner-script", "mountPath": "/script", "readOnly": True}
        ],
        "resources": workload.container_resources(
            cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="32Mi"
        ),
    }
    pod = {
        "restartPolicy": "Never",
        **workload.pod_shell("homelab-best-effort"),
        "containers": [container],
        "volumes": [
            {
                "name": "archive-pruner-script",
                "configMap": {"name": "karakeep-archive-pruner"},
            }
        ],
    }
    labels = {"app": "karakeep-archive-pruner", "netpol-baseline": "enforced"}
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {
            "name": "karakeep-archive-pruner",
            "namespace": ctx["k8s_namespace"],
        },
        "spec": {
            "schedule": ctx["karakeep_k8s_pruner_schedule"],
            "timeZone": ctx["tz"],
            # Forbid stops a scheduled run starting under the deploy gate's
            # out-of-schedule Job.
            "concurrencyPolicy": "Forbid",
            "startingDeadlineSeconds": 600,
            "successfulJobsHistoryLimit": 3,
            "failedJobsHistoryLimit": 3,
            "jobTemplate": {
                "spec": {
                    "activeDeadlineSeconds": ctx[
                        "karakeep_k8s_pruner_deadline_seconds"
                    ],
                    "ttlSecondsAfterFinished": ctx[
                        "karakeep_k8s_pruner_job_ttl_seconds"
                    ],
                    # A run recomputes its list, so the second one only finishes the first.
                    "backoffLimit": 1,
                    "template": {"metadata": {"labels": labels}, "spec": pod},
                }
            },
        },
    }


def chrome_deployment(ctx: Context) -> Manifest:
    version = {"path": "/json/version", "port": CHROME_PORT}
    container = {
        "name": "chrome",
        "image": ctx["karakeep_k8s_chrome_image"],
        "imagePullPolicy": "IfNotPresent",
        # Appended to the entrypoint's flags. A trailing --remote-debugging-port=9222 would
        # collide with socat on 9222, because the entrypoint puts headless-shell on 9223.
        "args": ["--disable-gpu", "--disable-dev-shm-usage", "--hide-scrollbars"],
        "ports": [{"containerPort": CHROME_PORT}],
        # uid 65534 must match the image's USER, so the API server guarantees it. Do not
        # copy it to the sibling Deployments: their root-owned /data and /root/.cache/uv
        # would break.
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=65534
        ),
        "volumeMounts": [
            # Default medium, not Memory: --disable-dev-shm-usage files are large per tab
            # and would count against the limit.
            {"name": "chrome-tmp", "mountPath": "/tmp"},
            # fontconfig's cache, the first cachedir the image's fonts.conf lists.
            # DECIDED: an emptyDir alone, no env var. fontconfig needs the directory to be
            # writable, not preserved, and it tries its other cache paths only when this one
            # fails.
            {"name": "chrome-fontconfig-cache", "mountPath": "/var/cache/fontconfig"},
        ],
        **_http_probes(version, ready_after=15, live_after=60),
        "resources": _resources(ctx, "chrome_"),
    }
    return _deployment(
        ctx,
        "karakeep-chrome",
        "RollingUpdate",
        # Exempt from the baseline, which would admit every port and expose unauthenticated
        # DevTools on 9222. The role's own fence admits app=karakeep alone.
        {"netpol-baseline-exempt": "true"},
        container,
        [
            {"name": "chrome-tmp", "emptyDir": {}},
            {"name": "chrome-fontconfig-cache", "emptyDir": {}},
        ],
    )


def meilisearch_deployment(ctx: Context) -> Manifest:
    # /health answers 200 without the master key, so httpGet works.
    health = {"path": "/health", "port": MEILI_PORT}
    claim = ctx["karakeep_k8s_meili_claim"]
    container = {
        "name": "meilisearch",
        "image": ctx["karakeep_k8s_meili_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": MEILI_PORT}],
        # Drop ALL — a Rust binary on a high port whose data is its own volume.
        #
        # Read-only root: the database, dumps and snapshots are relative to the image's
        # WORKDIR /meili_data, so never set workingDir or MEILI_DB_PATH elsewhere. Indexing,
        # the MEILI_UPGRADE_DB migration included, spills to the temp dir, the /tmp emptyDir.
        "securityContext": workload.hardened_security_context(),
        "env": [
            {"name": "MEILI_NO_ANALYTICS", "value": "true"},
            # Inert except on a version mismatch. The migration is not atomic, and recovery
            # is Reindex All Bookmarks.
            {"name": "MEILI_UPGRADE_DB", "value": "true"},
            _secret_env("MEILI_MASTER_KEY"),
        ],
        "volumeMounts": [
            {"name": "meilisearch-data", "mountPath": "/meili_data"},
            {"name": "meilisearch-tmp", "mountPath": "/tmp"},
        ],
        **_http_probes(health, ready_after=10, live_after=60),
        "resources": _resources(ctx, "meili_"),
    }
    return _deployment(
        ctx,
        "karakeep-meilisearch",
        # A ReadWriteOnce claim: a rolling update would
        # deadlock on the volume.
        "Recreate",
        {"netpol-baseline": "enforced"},
        container,
        # Starts empty and is never seeded. Rebuild it with Reindex All Bookmarks.
        [
            {"name": "meilisearch-data", "persistentVolumeClaim": {"claimName": claim}},
            # On disk, not Memory: an index build's spill files would count against the
            # memory limit.
            {"name": "meilisearch-tmp", "emptyDir": {}},
        ],
    )


def time_tagger_deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    # DECIDED: a plain (non-subPath) ConfigMap mount under a re-exec loop, so an edited script
    # takes effect after kubelet syncs, with no rollout.
    # The script writes no log file, so the command has no rotated-log prune.
    run = (
        # `fatal:` is a pattern the WorkloadLogErrors alert counts. At one run per 120s a
        # dead key passes its hourly threshold, and a short karakeep outage does not.
        "while true; do "
        "if python /script/karakeep-time-tagger.py --cache_file /tmp/bookmarks.temp "
        "--reset_all=True; then touch /tmp/healthy; sleep 3600; "
        "else echo 'fatal: reading-time run failed, retrying in 2 minutes' >&2; "
        "touch /tmp/healthy; sleep 120; fi; done"
    )
    # /tmp/healthy is touched after every attempt, failed or not, so only a hung run restarts
    # the container. The longest sleep is 3600s, so <4500 leaves a run 900s.
    healthy = (
        "import os,sys,time; "
        "sys.exit(0 if time.time()-os.stat('/tmp/healthy').st_mtime<4500 else 1)"
    )
    container = {
        "name": "time-tagger",
        "image": workload.built_image(ctx, "karakeep"),
        "imagePullPolicy": "IfNotPresent",
        "command": ["bash", "-c", run],
        "workingDir": "/work",
        # The script's packages are in the image (`templates/Dockerfile.j2`), so nothing writes
        # the root; the script writes only `/tmp`.
        "securityContext": workload.hardened_security_context(
            non_root=True,
            run_as_user=1000,
            run_as_group=1000,
        ),
        # Never set LOGURU_AUTOINIT=false: the library would remove the script's INFO
        # handler and ship every DEBUG line.
        "env": [
            {"name": "TZ", "value": ctx["tz"]},
            {
                "name": "KARAKEEP_PYTHON_API_ENDPOINT",
                "value": f"http://karakeep:{port}/api/v1/",
            },
            _secret_env("KARAKEEP_PYTHON_API_KEY"),
        ],
        "volumeMounts": [
            {"name": "time-tagger-script", "mountPath": "/script", "readOnly": True},
            {"name": "time-tagger-tmp", "mountPath": "/tmp"},
            {"name": "time-tagger-work", "mountPath": "/work"},
        ],
        "livenessProbe": {
            "exec": {"command": ["python3", "-c", healthy]},
            "initialDelaySeconds": 600,
            "periodSeconds": 60,
        },
        "resources": _resources(ctx, "tagger_"),
    }
    return _deployment(
        ctx,
        "karakeep-time-tagger",
        "RollingUpdate",
        {"netpol-baseline": "enforced"},
        container,
        [
            {
                "name": "time-tagger-script",
                "configMap": {"name": "karakeep-time-tagger"},
            },
            {"name": "time-tagger-tmp", "emptyDir": {}},
            {"name": "time-tagger-work", "emptyDir": {}},
        ],
        # A start gate: a run that starts before karakeep answers fails and logs a `fatal:`
        # line.
        init=_wait_container(
            ctx,
            "wait-for-karakeep",
            "import socket, time\n"
            "while True:\n"
            "    try:\n"
            f'        socket.create_connection(("karakeep", {port}), 5).close()\n'
            "        break\n"
            "    except OSError:\n"
            "        time.sleep(5)\n",
        ),
    )


def deployment(ctx: Context) -> Manifest:
    entry, domain = ctx["container_item"], ctx["domain"]
    port = entry["port"]
    hostname = entry.get("hostname", entry["name"])
    root = {"path": "/", "port": port}
    env = {
        "TZ": ctx["tz"],
        # s6-overlay's documented switch for a read-only root.
        "S6_READ_ONLY_ROOT": "1",
        "DATA_DIR": "/data",
        "LOG_LEVEL": "warn",
        # Truthy on any non-empty string, "false" included.
        "NO_COLOR": "1",
        # Service names, resolved through the cluster's DNS.
        "MEILI_ADDR": f"http://karakeep-meilisearch:{MEILI_PORT}",
        "BROWSER_WEB_URL": f"http://karakeep-chrome:{CHROME_PORT}",
        # Must be the hostname browsers arrive on. A wrong value breaks login without
        # failing startup.
        "NEXTAUTH_URL": f"https://{hostname}.{domain}",
        # Upstream defaults to `*`. List only the two routed origins: any other is refused.
        "AUTH_TRUSTED_ORIGINS": (
            f"https://{hostname}.{domain},https://{hostname}.local.{domain}"
        ),
        # The public /api/trpc/ bypass reaches apiKeys.exchange, which trades a password for
        # an API key. The app ignores DISABLE_NEW_USERS_REGISTRATION, and
        # RATE_LIMITING_ENABLED defaults to false, so the exchange's limit never runs without it.
        "DISABLE_SIGNUPS": "true",
        "RATE_LIMITING_ENABLED": "true",
        # A public request arrives with X-Forwarded-For `client, edge`; skipping the
        # Cloudflare edge keys the limit on the client rather than one bucket per edge.
        "TRUSTED_PROXIES": ",".join(ctx["cloudflare_ips"]),
        # No screenshots: each is new blocks in the data claim's weekly B2 backup, and the
        # card falls back to the page's own preview image. The archive pruner drains the
        # ones already stored.
        "CRAWLER_STORE_SCREENSHOT": "false",
        # The app has only OpenAI and Ollama clients, so it reaches Claude through Anthropic's
        # OpenAI-compatible endpoint, which refuses INFERENCE_OUTPUT_SCHEMA=json.
        "OPENAI_BASE_URL": "https://api.anthropic.com/v1",
        "INFERENCE_TEXT_MODEL": "claude-haiku-5-5",
        "INFERENCE_IMAGE_MODEL": "claude-haiku-5-5",
        "INFERENCE_ENABLE_AUTO_TAGGING": "true",
        # The model's thinking counts toward this cap, and the endpoint ignores
        # OPENAI_REASONING_EFFORT. The app's default, 2048, can end a reply before its tags.
        "INFERENCE_MAX_OUTPUT_TOKENS": "8192",
        # Tagging is network-bound, so 3 workers. More risk 429s and silently
        # dropped jobs.
        "INFERENCE_NUM_WORKERS": "3",
    }
    container = {
        "name": "karakeep",
        "image": ctx["karakeep_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        # Drop ALL with no cap_add — a Node app on a high port. The seeded tree is
        # root-owned and this image runs as root, so nothing
        # here needs CHOWN or DAC_OVERRIDE.
        #
        # /run is an emptyDir (`karakeep-run` below) because the image ships it owned by
        # `node`. s6-overlay's preinit chowns /run to the container uid when the two differ,
        # which fails without CHOWN. The kubelet creates an emptyDir owned by root.
        #
        # Read-only root: s6-overlay writes only /run. The workers and the tools they spawn
        # (yt-dlp, monolith, ghostscript, SQLite's temp store) write to /tmp. Anything else
        # needs its own emptyDir.
        "securityContext": workload.hardened_security_context(),
        "env": [
            *({"name": name, "value": value} for name, value in env.items()),
            _secret_env("MEILI_MASTER_KEY"),
            _secret_env("NEXTAUTH_SECRET"),
            _secret_env("OPENAI_API_KEY"),
        ],
        "volumeMounts": [
            {"name": "karakeep-data", "mountPath": "/data"},
            {"name": "karakeep-next-cache", "mountPath": "/app/apps/web/.next/cache"},
            {"name": "karakeep-run", "mountPath": "/run"},
            {"name": "karakeep-tmp", "mountPath": "/tmp"},
        ],
        **_http_probes(root, ready_after=20, live_after=90),
        "resources": _resources(ctx, ""),
    }
    return _deployment(
        ctx,
        "karakeep",
        # A ReadWriteOnce claim: a rolling update would deadlock on the
        # volume.
        "Recreate",
        {"netpol-baseline": "enforced"},
        container,
        [
            {
                "name": "karakeep-data",
                "persistentVolumeClaim": {"claimName": ctx["karakeep_k8s_claim"]},
            },
            # A Memory emptyDir: root lacks DAC_OVERRIDE on the node-owned image
            # directory. It counts against the memory limit.
            {
                "name": "karakeep-next-cache",
                "emptyDir": {"medium": "Memory", "sizeLimit": "256Mi"},
            },
            # Memory because s6 expects a tmpfs at /run. It counts against the memory
            # limit.
            {
                "name": "karakeep-run",
                "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"},
            },
            # On disk, not Memory: video, PDF and upload temp files would count against the
            # memory limit.
            {"name": "karakeep-tmp", "emptyDir": {}},
        ],
        # Gates on readiness, not start order: a Service has no endpoints until its probe
        # passes.
        init=_wait_container(
            ctx,
            "wait-for-deps",
            "import socket, time\n"
            f'for host, port in (("karakeep-chrome", {CHROME_PORT}), '
            f'("karakeep-meilisearch", {MEILI_PORT})):\n'
            "    while True:\n"
            "        try:\n"
            "            socket.create_connection((host, port), 5).close()\n"
            "            break\n"
            "        except OSError:\n"
            "            time.sleep(5)\n",
        ),
    )
