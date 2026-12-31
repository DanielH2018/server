"""crowdsec's manifests: the LAPI pod, the jobs sidecar's code and the home-IP lookup."""

from renderer.builders import workload
from renderer.builders.payload import role_scripts
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest_job import (
    digest_job,
    roll_digest8,
)

from .builder_lib.config import config_secret, env_secret
from .builder_lib.engine import deployment, service
from .builder_lib.jobs import (
    home_ips_configmap,
    home_ips_cronjob,
    home_ips_rbac,
    jobs_configmap,
    jobs_rbac,
)


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "config-secret.yaml": [config_secret(ctx), env_secret(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "home-ips-configmap.yaml": [home_ips_configmap(ctx)],
        "home-ips-cronjob.yaml": [home_ips_cronjob(ctx)],
        "home-ips-rbac.yaml": home_ips_rbac(ctx),
        "jobs-configmap.yaml": jobs_configmap(ctx),
        "jobs-rbac.yaml": jobs_rbac(ctx),
        "service.yaml": [service(ctx)],
    }


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """`crowdsec-verify`: the Job that proves the edge enforces a LAPI ban.

    The Job runs `files/crowdsec_verify.py` with no `pods/exec` grant. It bans daniel-pi0
    through LAPI's machine API, reads the edge's answers to the Pi's probe from Prometheus,
    and lifts the ban in every exit path. It logs in as the `crowdsec-verify` machine, which
    the `lapi-register` initContainer on the crowdsec pod registers.

    The spec carries `roll_digest8` of the inputs that roll the crowdsec pod: the Deployment,
    the `crowdsec-jobs` ConfigMap, and the `crowdsec-config` and
    `crowdsec-env` Secrets. So every change that rolls the pod renames the Job, and Flux runs
    it again.

    The pod is `app: crowdsec-verify`, execs into nothing, and dials two fences that list it:
    the LAPI port of netpol-baseline's `crowdsec`, and Prometheus through
    `prometheus_callers`. Without a peer, the helper's 60 seconds of refused connects run out
    and the Job fails closed.
    """
    name = "crowdsec-verify"
    namespace = ctx["k8s_namespace"]
    lapi = (
        f"http://crowdsec.{namespace}.svc.cluster.local:{ctx['crowdsec_k8s_lapi_port']}"
    )
    env = [
        {"name": "LAPI_URL", "value": lapi},
        {"name": "LAPI_MACHINE", "value": name},
        workload.secret_env("LAPI_PASSWORD", "crowdsec-env", "AGENT_PASSWORD"),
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
            "value": roll_digest8(ctx, "deployment.yaml"),
        },
    ]
    head = {
        # A retry would ban the Pi a second time, and a flaky check must fail rather than
        # pass on it.
        "backoffLimit": 0,
        # Login, ban and read-back at 10s each plus 60s of connect retries, the 300s window,
        # the 180s outage grace, the last reads and the lift, with slack. The renderer raises
        # the `crowdsec-verify` timeout above it (`ordering.verify_timeout`).
        "activeDeadlineSeconds": 660,
    }
    scripts = role_scripts(ctx, "files/crowdsec_verify.py")
    return {
        "job.yaml": digest_job(ctx, name, scripts, head, env, script_dir="/job"),
    }
