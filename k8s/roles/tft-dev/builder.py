"""tft-dev's manifests: the LAN route onto homelab-tft-dev.service on daniel-box."""

from renderer.builders import edge
from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "ingressroute.yaml": edge.default_ingressroutes(
            ctx, rate_limit="rate-limit-tft-assistant"
        ),
        "service.yaml": edge.host_service(ctx),
    }
