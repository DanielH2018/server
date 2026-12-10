"""karakeep's manifests: the app, its headless Chrome, its search index, the time-tagger and the archive pruner."""

from renderer.builders import edge, workload
from renderer.builders.payload import repo_file, role_file
from renderer.builders.role import Context, Manifest

CHROME_PORT = 9222
MEILI_PORT = 7700

# The time-tagger's runtime packages, installed at every container start. Each is pinned so
# a start does not re-resolve it to the newest release on PyPI. Renovate's custom manager
# reads every `name==version` in this file, so write that form nowhere else in it.
TAGGER_PACKAGES = [
    "karakeep-python-api==1.9.1",
    "fire==0.7.1",
    "tqdm==4.70.1",
    "beautifulsoup4==4.15.0",
    "loguru==0.7.3",
]

# Needs unsafe-inline and unsafe-eval, so it blocks external loads, not inline injection.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; base-uri 'self'; object-src 'none'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https:; font-src 'self' data:; "
    "connect-src 'self'; media-src 'self' data: blob:; frame-src 'self' blob:; "
    "worker-src 'self' blob:; manifest-src 'self'; frame-ancestors 'self'; "
    "form-action 'self'"
)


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
            #
            # The prefix is the ONE path the widget reads: it renders
            # `{url}/api/v1/{endpoint}` with a single `users/me/stats` endpoint
            # (src/widgets/karakeep/widget.js in gethomepage/homepage). A wider `/api/`
            # would also match next-auth's `/api/auth/*`, the password login that stays
            # behind Authelia on the public name and would be open to every pod on the
            # `.local` one. Widen it only with the widget source in hand, and never past
            # `/api/v1/`: tests/services/apps/test_karakeep_public_bypass.py refuses a
            # prefix that reaches next-auth.
            edge.monitoring_route(
                ctx,
                "/api/v1/users/me/stats",
                extra_client_cidrs=[ctx["k3s_pod_cidr"]],
            ),
        ],
        "middleware.yaml": [csp_middleware(ctx)],
        # Each fence ships with this role, not in k8s/roles/netpol-baseline/, because the
        # app's `wait-for-deps` init container retries both backends in an unbounded loop:
        # without the fences the pod sits in Init forever, with no restart count to read. A
        # dependency in a sibling role gives `build_k8s_dep_map` no ordering edge
        # (scripts/renderer/template_filters/toposort.py).
        # tests/services/apps/test_karakeep_backend_policies.py pins the co-location and
        # holds each fence's port to its containerPort and Service port.
        #
        # Neither reads `netpol_baseline_enforced`. That lever is a default of the
        # netpol-baseline role, so it does not resolve here, and it exists to restore
        # reachability in a rollback: the only path to either backend is the one its fence
        # grants.
        #
        # Chrome renders attacker-supplied pages and is exempt from the baseline, so its
        # fence is the pod's whole policy: karakeep on 9222, and no traefik, prometheus or
        # node bridge on any port.
        "networkpolicy-chrome.yaml": [fence(ctx, "karakeep-chrome")],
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
            "data": {
                "karakeep_archive_pruner.py": role_file(
                    ctx, "files/karakeep_archive_pruner.py"
                )
                + "\n",
                "flux_job_connect.py": repo_file(
                    ctx, "scripts/renderer/job_files/flux_job_connect.py"
                )
                + "\n",
            },
        },
    ]


def csp_middleware(ctx: Context) -> Manifest:
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "Middleware",
        # Per-role because Traefik's allowCrossNamespace is off.
        "metadata": {"name": "csp-karakeep", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "headers": {
                "customResponseHeaders": {
                    "Content-Security-Policy": CONTENT_SECURITY_POLICY
                }
            }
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
        "image": ctx["karakeep_k8s_tagger_image"],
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
            # The budget of the drain's wait, `manifests_rollout_timeout` in seconds. The
            # two must move together, or `rollout status` fails at the 600s default.
            "progressDeadlineSeconds": int(
                ctx["karakeep_k8s_rollout_timeout"].removesuffix("s")
            ),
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
        "image": ctx["karakeep_k8s_tagger_image"],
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
                    "backoffLimit": 0,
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
            # DECIDED: an emptyDir alone, no env var.
            # fontconfig's cache. This is the FIRST entry in the cachedir list the image's
            # fonts.conf ships, so with a read-only root and no mount here fontconfig finds
            # nothing writable — it logs `Fontconfig error: No writable cache directories`
            # once per chrome process and rescans the whole font tree on each start.
            # An emptyDir is the whole fix: fontconfig needs the directory to be writable,
            # not preserved, and one rescan per pod is what it costs. No env var goes with
            # it — the two fallbacks in that log (`$HOME/.cache/fontconfig`,
            # `$HOME/.fontconfig`, with HOME=/nonexistent for uid 65534) are only consulted
            # when this path fails, so XDG_CACHE_HOME would be redundant, and FONTCONFIG_PATH
            # names the CONFIG dir rather than the cache and would change font discovery.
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
    container = {
        "name": "meilisearch",
        "image": ctx["karakeep_k8s_meili_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": MEILI_PORT}],
        # Drop ALL — a Rust binary on a high port whose data is its own volume.
        #
        # DECIDED: no readOnlyRootFilesystem here, though a steady-state meilisearch writes
        # only under /meili_data. MEILI_UPGRADE_DB below runs the in-place index migration on
        # exactly one start — the first after an image bump — and on no other. A read-only
        # root would therefore pass the deploy that introduces it and could still break a
        # future Renovate bump, whose recovery is a full "Reindex All Bookmarks". A change
        # whose riskiest path is structurally unexercised by the deploy that validates it is
        # the shape that lands green and is inert; the migration is the reason to decline it
        # here, not an absence of evidence about the steady state.
        "securityContext": workload.hardened_security_context(
            writable_root="not tried read-only"
        ),
        "env": [
            {"name": "MEILI_NO_ANALYTICS", "value": "true"},
            # Inert except on a version mismatch. The migration is not atomic, and recovery
            # is Reindex All Bookmarks.
            {"name": "MEILI_UPGRADE_DB", "value": "true"},
            _secret_env("MEILI_MASTER_KEY"),
        ],
        "volumeMounts": [{"name": "meilisearch-data", "mountPath": "/meili_data"}],
        **_http_probes(health, ready_after=10, live_after=60),
        "resources": _resources(ctx, "meili_"),
    }
    return _deployment(
        ctx,
        "karakeep-meilisearch",
        # A ReadWriteOnce claim on a single Longhorn replica: a rolling update would
        # deadlock on the volume.
        "Recreate",
        {"netpol-baseline": "enforced"},
        container,
        # Starts empty and is never seeded. Rebuild it with Reindex All Bookmarks.
        [
            {
                "name": "meilisearch-data",
                "persistentVolumeClaim": {"claimName": ctx["karakeep_k8s_meili_claim"]},
            }
        ],
    )


def time_tagger_deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    # DECIDED: a plain (non-subPath) ConfigMap mount under a re-exec loop, so an edited script
    # takes effect after kubelet syncs, with no rollout.
    # The script writes no log file, so the command has no rotated-log prune.
    run = (
        f"uv pip install {' '.join(TAGGER_PACKAGES)} -q --system && "
        "while true; do "
        "python /script/karakeep-time-tagger.py --cache_file /tmp/bookmarks.temp "
        "--reset_all=True && touch /tmp/healthy; sleep 900; done"
    )
    # /tmp/healthy is touched only after a successful run. The loop sleeps 900s, so <2100
    # allows one missed cycle.
    healthy = (
        "import os,sys,time; "
        "sys.exit(0 if time.time()-os.stat('/tmp/healthy').st_mtime<2100 else 1)"
    )
    container = {
        "name": "time-tagger",
        "image": ctx["karakeep_k8s_tagger_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["bash", "-c", run],
        "workingDir": "/work",
        # uid 1000, and the IMAGE is what makes that possible: a securityContext cannot reach
        # the two reasons the stock uv image needs root, the uv cache under Debian's 0700
        # `/root` and `uv pip install --system` writing into the image's own site-packages.
        # `templates/Dockerfile.j2` chowns site-packages to 1000 and relocates the cache to
        # `/uv-cache` via `UV_CACHE_DIR`; read it before changing either path here. No
        # DAC_OVERRIDE and no added capability: the container owns what it writes instead of
        # overriding the permission check.
        #
        # DECIDED: no readOnlyRootFilesystem here, unlike the wait-for-karakeep init container
        # above. The `uv pip install ... --system` in the command block installs five packages
        # into the interpreter's site-packages, on the image's own root filesystem, on EVERY
        # container start — `--system` is what targets it there rather than a venv. A read-only
        # root makes that first command fail, so the container never reaches the script. The
        # chown changes who may write that path, never whether the path is writable, so the
        # in-cluster build does not reopen this.
        # Redirecting the install into a mounted emptyDir instead (a venv on /work, or
        # PYTHONUSERBASE) would make read-only reachable, but it re-resolves the same install
        # against a cache that no longer persists and changes how the container boots — a
        # bigger change than the hardening it buys.
        "securityContext": workload.hardened_security_context(
            writable_root="not tried read-only",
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
            # Matches UV_CACHE_DIR in Dockerfile.j2. An emptyDir is 0777, so uid 1000
            # writes it.
            {"name": "time-tagger-uv-cache", "mountPath": "/uv-cache"},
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
            {"name": "time-tagger-uv-cache", "emptyDir": {}},
            {"name": "time-tagger-work", "emptyDir": {}},
        ],
        # A start gate: a tagger that starts before karakeep restart-loops, because its
        # liveness needs a successful run.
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
        "OPENAI_BASE_URL": "https://generativelanguage.googleapis.com/v1beta",
        "INFERENCE_TEXT_MODEL": "gemini-2.5-flash-lite",
        "INFERENCE_IMAGE_MODEL": "gemini-2.5-flash-lite",
        "INFERENCE_TAGS_ENABLED": "true",
        # Tagging is network-bound, so 3 workers. More risk Gemini 429s and silently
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
        # /run is an emptyDir (`karakeep-run` below) because of that missing CHOWN. Since
        # 0.34.0 the image ships `/run` owned by `node`.
        # s6-overlay's preinit chowns /run to the container uid whenever the two differ, and
        # without CHOWN that exits 111 before the app starts. kubelet creates an
        # emptyDir owned by root, so preinit finds uid 0 on uid 0 and changes nothing. The
        # image puts nothing else in /run, so the mount hides nothing.
        #
        # DECIDED: no readOnlyRootFilesystem here, unlike the chrome sidecar and the
        # wait-for-deps init container above. Three facts, and the third is why this is
        # recorded rather than tried:
        #   1. PID 1 is s6-overlay's `/init` (upstream `docker/Dockerfile`'s ENTRYPOINT, and the
        #      process was measured as s6-svscan at uid 0 — see the ("karakeep",
        #      "karakeep") entry in _ENTRYPOINT_DROPS,
        #      tests/k8s/workloads/test_container_security_context.py). s6 rebuilds its whole
        #      service tree under /run on every start. /run is already an emptyDir, but a
        #      read-only root also needs S6_READ_ONLY_ROOT=1, which changes how the init
        #      itself boots.
        #   2. The image hardcodes HOME=/root, so anything cache-writing lands on the root
        #      filesystem rather than a mounted path. That is its own open issue; it is not
        #      fixed here.
        #   3. Guessing wrong is a manual recovery, not a rollback: k8s_autodeploy is false,
        #      strategy is Recreate, and the PVC is ReadWriteOnce, so the old pod is gone
        #      before the replacement's mounts are known-good.
        # Measuring the writable-path set would settle 1 and 2, and it needs a deploy — the
        # read-only ServiceAccount is Forbidden on pods/exec, so no live census is possible
        # from a review session.
        "securityContext": workload.hardened_security_context(
            writable_root="not tried read-only"
        ),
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
        ],
        **_http_probes(root, ready_after=20, live_after=90),
        "resources": _resources(ctx, ""),
    }
    return _deployment(
        ctx,
        "karakeep",
        # A ReadWriteOnce claim with one replica: a rolling update would deadlock on the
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
