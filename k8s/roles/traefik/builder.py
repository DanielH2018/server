"""traefik's manifests: the ingress edge, its RBAC, its config and its own route.

Three switches choose the files. `traefik_k8s_manage_crowdsec` adds the bouncer's Secret, the
source of the bouncer and real-IP plugins, and the edge self-check route,
`traefik_k8s_manage_acme` the Cloudflare token Secret, and `traefik_k8s_manage_livesync_gate` the
file-provider gate Secret. The tag prunes, so a switch turned off makes Flux delete the objects
it stopped writing.
"""

from lib.guard_jinja_env import ansible_bool
from renderer.builders import workload
from renderer.builders.payload import role_scripts
from renderer.builders.role import Context, Manifest
from renderer.builders.route_copies import origin_pull_ca_secret
from renderer.renderer_lib.digest_job import (
    digest_job,
    key_ciphertext_digest,
    verify_sa,
)

from .builder_lib.configs import (
    bouncer_plugin,
    cloudflare_token,
    crowdsec_secret,
    livesync_gate,
    repo_plugin,
    static_config,
)
from .builder_lib.deployment import deployment
from .builder_lib.middlewares import edge_middlewares
from .builder_lib.rbac import service_account_and_binding, watched_rbac
from .builder_lib.routes import (
    edge_selfcheck_route,
    metrics_service,
    service,
)


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    with_crowdsec = ansible_bool(ctx["traefik_k8s_manage_crowdsec"])
    files = {
        # One file, so a single apply moves the cluster and namespaced halves together.
        "rbac.yaml": watched_rbac(ctx),
        "rbac-binding.yaml": service_account_and_binding(ctx),
        "static-config.yaml": [static_config(ctx)],
        "dynamic.yaml": edge_middlewares(ctx, with_crowdsec),
        "deployment.yaml": [deployment(ctx)],
        "service.yaml": [service(ctx)],
        "metrics-service.yaml": [metrics_service(ctx)],
        "sessionstrip-plugin.yaml": [
            repo_plugin(ctx, "sessionstrip", "sessionstrip.go")
        ],
        # A Secret: the only shape `clientAuth.secretNames` reads. The CA content is public.
        "origin-pull-secret.yaml": [origin_pull_ca_secret(ctx, ctx["k8s_namespace"])],
    }
    if with_crowdsec:
        files |= {
            "edge-selfcheck-ingressroute.yaml": [edge_selfcheck_route(ctx)],
            "cloudflare-realip-plugin.yaml": [
                repo_plugin(ctx, "cloudflare-realip", "cloudflarerealip.go")
            ],
            "crowdsec-bouncer-plugin.yaml": [bouncer_plugin(ctx)],
            "crowdsec-secret.yaml": [crowdsec_secret(ctx)],
        }
    if ansible_bool(ctx["traefik_k8s_manage_acme"]):
        files["cf-token-secret.yaml"] = [cloudflare_token(ctx)]
    if ansible_bool(ctx["traefik_k8s_manage_livesync_gate"]):
        files["livesync-gate-secret.yaml"] = [livesync_gate(ctx)]
    return files


def precheck(ctx: Context) -> dict[str, list[Manifest]]:
    """`traefik-precheck`: refuse a bouncer key the CrowdSec LAPI rejects, before Traefik rolls.

    A rotation that lands while a bouncer row is named exactly `k8straefik` leaves the LAPI
    holding the old key's hash, until the hourly bouncer prune removes the row. The new pod's startupProbe catches that through AppSec's 401, but traefik rolls
    `Recreate`, so by then no old pod serves. `traefik` depends on `traefik-precheck`, which
    copies traefik's edges, `crowdsec` among them. So the Job runs once the LAPI is Ready, and
    while it fails, Flux holds `traefik` and the old pod keeps serving.

    The key comes from the `traefik-precheck` Secret, not from `traefik-crowdsec`, which is in
    `traefik` and has not applied when this Job runs. The spec carries the key's
    ciphertext digest, so a rotation renames the Job and Flux runs it again: a Job
    that kept its name would satisfy `dependsOn` with the previous key's pass.

    `traefik_k8s_bouncer_key_precheck` switches the Job; its `DECIDED:` comment in the
    defaults says why the Job and its fence peer land in separate revisions.

    The ServiceAccount renders even with the Job off, so `traefik-precheck` exists, and
    `traefik` depends on it, before the Job does. It has no Role: the Job talks to the LAPI
    over HTTP.
    """
    name = "traefik-precheck"
    sa = [verify_sa(ctx, name)]
    if not (
        ansible_bool(ctx["traefik_k8s_bouncer_key_precheck"])
        and ansible_bool(ctx["traefik_k8s_manage_crowdsec"])
    ):
        return {"rbac.yaml": sa}
    namespace = ctx["k8s_namespace"]
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": namespace},
        "type": "Opaque",
        "stringData": {"lapi_key": ctx["crowdsec_k8s_bouncer_api_key"]},
    }
    lapi = (
        f"http://crowdsec.{namespace}.svc.cluster.local:{ctx['crowdsec_k8s_lapi_port']}"
    )
    job = digest_job(
        ctx,
        name,
        role_scripts(ctx, "files/traefik_bouncer_key_precheck.py"),
        # No retry. A check that fails must not pass on its second try. The deadline is one
        # HEAD of 10s, plus the helper's 60s of connect retries, with slack.
        {"backoffLimit": 0, "activeDeadlineSeconds": 120},
        [
            {"name": "LAPI_URL", "value": lapi},
            workload.secret_env("BOUNCER_KEY", name, "lapi_key"),
            {
                "name": "BOUNCER_KEY_DIGEST",
                "value": key_ciphertext_digest(ctx, "crowdsec_k8s_bouncer_api_key"),
            },
        ],
        container="precheck",
        # A read-only check that runs before `traefik` applies, the kind `traefik-precheck`
        # admits.
        annotations={"homelab/job-kind": "precheck"},
    )
    return {"bouncer-key.yaml": [secret, *job], "rbac.yaml": sa}
