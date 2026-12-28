"""cloudflare-ddns's manifests: one updater for the proxied apex and the DNS-only records.

`render_secrets` writes the `cloudflare-ddns` Secret it reads.
"""

from renderer.builders import workload
from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {"deployment.yaml": [deployment(ctx)]}


def deployment(ctx: Context) -> Manifest:
    """The updater Deployment, which keeps the A records of the apex and two names current."""
    domain = ctx["domain"]
    container = {
        "name": "cloudflare-ddns",
        "image": ctx["cloudflare_ddns_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        # `runAsNonRoot` alone does not pin a uid, and the kubelet refuses an image that
        # names its user.
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=1000
        ),
        "env": [
            {
                "name": "CLOUDFLARE_API_TOKEN_FILE",
                "value": "/etc/ddns-secrets/cf_dns_token",
            },
            # minecraft is archived and its record stays out: an A record for a nonexistent
            # server exposes the raw home IP.
            {
                "name": "DOMAINS",
                "value": f"{domain},valheim.{domain},wireguard.{domain}",
            },
            # Cloudflare's proxy carries no UDP, so the game and WireGuard names are DNS-only.
            {"name": "PROXIED", "value": f"is({domain})"},
            {"name": "IP6_PROVIDER", "value": "none"},
        ],
        "volumeMounts": [
            # /etc, not /run/secrets: on a distro-based image /run/secrets shadows the
            # ServiceAccount token mount.
            {
                "name": "cloudflare-ddns-token",
                "mountPath": "/etc/ddns-secrets",
                "readOnly": True,
            }
        ],
        "resources": workload.container_resources(
            cpu_limit=ctx["cloudflare_ddns_k8s_cpu_limit"],
            mem_limit=ctx["cloudflare_ddns_k8s_mem_limit"],
            cpu_request=ctx["cloudflare_ddns_k8s_cpu_request"],
            mem_request=ctx["cloudflare_ddns_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "cloudflare-ddns", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "cloudflare-ddns"}},
            "template": {
                "metadata": {
                    "labels": {"app": "cloudflare-ddns", "netpol-baseline": "enforced"}
                },
                "spec": {
                    **workload.pod_shell("homelab-best-effort"),
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "cloudflare-ddns-token",
                            "secret": {
                                "secretName": "cloudflare-ddns",
                                "items": [
                                    {"key": "cf_dns_token", "path": "cf_dns_token"}
                                ],
                            },
                        }
                    ],
                },
            },
        },
    }
