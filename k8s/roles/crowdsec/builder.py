"""crowdsec's manifests: the LAPI pod, the jobs sidecar's code and the home-IP lookup."""

import hashlib
import json

from lib import yaml_fast
from lib.json_types import as_object
from renderer.builders import workload
from renderer.builders.payload import role_file, role_scripts
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest_job import (
    NOBODY,
    VERIFY_KIND,
    named_job,
    roll_digest8,
    script_configmap,
    script_container,
    verify_sa,
)

from .builder_lib.config import config_secret, env_secret
from .builder_lib.engine import deployment, service
from .builder_lib.jobs import (
    home_ips_configmap,
    home_ips_cronjob,
    home_ips_rbac,
    jobs_configmap,
)


# What decides how Traefik enforces a ban, among the values of traefik's defaults.
EDGE_VALUES = (
    "traefik_k8s_image",
    "traefik_k8s_bouncer_plugin_version",
    "traefik_k8s_bouncer_settings",
)


def _edge_digest8(ctx: Context) -> str:
    """The digest of EDGE_VALUES as traefik's defaults write them, and of nothing else there."""
    defaults = as_object(
        yaml_fast.safe_load(role_file(ctx, "defaults/main.yml", role="traefik")),
        "traefik's defaults/main.yml",
    )
    values = json.dumps([defaults[name] for name in EDGE_VALUES], sort_keys=True)
    return hashlib.sha256(values.encode()).hexdigest()[:8]


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "config-secret.yaml": [config_secret(ctx), env_secret(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "home-ips-configmap.yaml": [home_ips_configmap(ctx)],
        "home-ips-cronjob.yaml": [home_ips_cronjob(ctx)],
        "home-ips-rbac.yaml": home_ips_rbac(ctx),
        "jobs-configmap.yaml": jobs_configmap(ctx),
        "service.yaml": [service(ctx)],
    }


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """`crowdsec-verify`: the Job that proves the edge enforces a LAPI ban.

    The Job runs `files/crowdsec_verify.py` with no `pods/exec` grant. It bans daniel-pi0
    through LAPI's machine API, reads the edge's answers to the Pi's probe from Prometheus,
    and lifts the ban in every exit path. It logs in as the `crowdsec-verify` machine, which
    the `lapi-register` initContainer on the crowdsec pod registers.

    The spec carries `roll_digest8` of the inputs that roll the crowdsec pod: the Deployment,
    the `crowdsec-jobs` and home-IP ConfigMaps, and the `crowdsec-config` and
    `crowdsec-env` Secrets. So every change that rolls the pod renames the Job, and Flux runs
    it again. It also carries a digest of `EDGE_VALUES`, so the check runs again when Traefik's
    image, the bouncer plugin's version or the bouncer's settings change.

    The pod is `app: crowdsec-verify`, execs into nothing, and dials two fences that list it:
    the LAPI port of netpol-baseline's `crowdsec`, and Prometheus through
    `prometheus_callers`. Without a peer, the helper's 60 seconds of refused connects run out
    and the Job fails closed.
    """
    name = "crowdsec-verify"
    namespace = ctx["k8s_namespace"]
    script = "crowdsec_verify.py"
    docs = ctx["manifests_documents"]
    configmap = script_configmap(
        namespace,
        name,
        role_scripts(ctx, f"files/{script}"),
    )
    lapi = (
        f"http://crowdsec.{namespace}.svc.cluster.local:{ctx['crowdsec_k8s_lapi_port']}"
    )
    env = [
        {"name": "LAPI_URL", "value": lapi},
        {"name": "LAPI_MACHINE", "value": name},
        workload.secret_env("LAPI_PASSWORD", name, "lapi_password"),
        # daniel-pi0's address, the client address Traefik sees for the Pi's probe.
        {"name": "BAN_IP", "value": ctx["hosts"]["daniel-pi0"]["server_ip"]},
        # The decision outlives the window, and the script lifts it the moment it ends.
        {"name": "BAN_DURATION", "value": "15m"},
        {
            "name": "PROMETHEUS_URL",
            "value": f"http://prometheus.{ctx['k8s_observability_namespace']}"
            ".svc.cluster.local:9090",
        },
        # One 1-minute probe period, one 1-minute scrape and its 30s timeout, with slack.
        {"name": "WINDOW_SECONDS", "value": "300"},
        # How long the script waits, in all, while Prometheus cannot scrape the Pi.
        {"name": "OUTAGE_GRACE_SECONDS", "value": "180"},
        {
            "name": "CROWDSEC_ROLL_DIGEST8",
            "value": roll_digest8(
                ctx,
                docs["deployment.yaml"]
                + docs["home-ips-configmap.yaml"]
                + docs["jobs-configmap.yaml"],
                docs["config-secret.yaml"],
            ),
        },
        {"name": "TRAEFIK_ROLL_DIGEST8", "value": _edge_digest8(ctx)},
    ]
    spec = {
        # A retry would ban the Pi a second time, and a flaky check must fail rather than
        # pass on it.
        "backoffLimit": 0,
        # Login, ban and read-back at 10s each plus 60s of connect retries, the 300s window,
        # the 180s outage grace, the last reads and the lift, with slack. The renderer raises
        # the `crowdsec-verify` timeout above it (`ordering.verify_timeout`).
        "activeDeadlineSeconds": 660,
        "template": {
            "metadata": {"labels": {"app": name}},
            "spec": {
                "serviceAccountName": name,
                # The Job reads no Kubernetes API, so its pod holds no token.
                "automountServiceAccountToken": False,
                "restartPolicy": "Never",
                "enableServiceLinks": False,
                "securityContext": NOBODY,
                "containers": [script_container(ctx, "verify", "/job", script, env)],
                "volumes": [
                    {
                        "name": "script",
                        "configMap": {"name": configmap["metadata"]["name"]},
                    }
                ],
            },
        },
    }
    return {
        "job.yaml": [configmap, named_job(namespace, name, spec, VERIFY_KIND)],
        # No Role: the Job talks to LAPI as a CrowdSec machine and to Prometheus over HTTP.
        # Its LAPI credential is the agents' shared password.
        "rbac.yaml": [
            verify_sa(ctx, name),
            {
                "apiVersion": "v1",
                "kind": "Secret",
                "metadata": {"name": name, "namespace": namespace},
                "type": "Opaque",
                "stringData": {"lapi_password": ctx["crowdsec_k8s_agent_password"]},
            },
        ],
    }
