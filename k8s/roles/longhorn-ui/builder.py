"""longhorn-ui's manifests: the route to the upstream Longhorn UI and what the route names."""

from renderer.builders import edge
from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    entry = ctx["container_item"]
    return {
        # `longhorn-frontend` is the upstream Service. `public=False`: the UI deletes
        # volumes and backups, and only the authelia middleware gates it.
        "ingressroute.yaml": edge.ingressroutes(
            ctx,
            "longhorn-frontend",
            entry["hostname"],
            entry["port"],
            ctx["k8s_longhorn_namespace"],
            public=False,
        ),
        "middlewares.yaml": middlewares(ctx),
    }


def middlewares(ctx: Context) -> list[Manifest]:
    """The middlewares and the TLSOption the route names, in the route's own namespace.

    Each is a copy of an original in traefik's or authelia's role, because
    `allowCrossNamespace` is off, and a copy can drift from its original.
    `tests/k8s/edge/test_forwardauth_rebuilds_request_target.py` holds every copy of
    authelia's forward-auth pair together.
    """
    namespace = ctx["k8s_longhorn_namespace"]

    def traefik(kind: str, name: str, spec: Manifest) -> Manifest:
        return {
            "apiVersion": "traefik.io/v1alpha1",
            "kind": kind,
            "metadata": {"name": name, "namespace": namespace},
            "spec": spec,
        }

    return [
        traefik(
            "Middleware",
            "rate-limit",
            {"rateLimit": {"average": 300, "burst": 150, "period": "1m"}},
        ),
        traefik(
            "Middleware",
            "authelia-strip-forwarded-target",
            {
                "headers": {
                    "customRequestHeaders": {
                        "X-Forwarded-Host": "",
                        "X-Forwarded-Uri": "",
                        "X-Forwarded-Method": "",
                    }
                }
            },
        ),
        # No route names this one: only the `authelia` chain below may.
        traefik(
            "Middleware",
            "authelia-forwardauth",
            {
                "forwardAuth": {
                    "address": f"http://authelia.{ctx['k8s_namespace']}.svc.cluster.local"
                    ":9091/api/authz/forward-auth",
                    "trustForwardHeader": True,
                    "authResponseHeaders": [
                        "Remote-User",
                        "Remote-Groups",
                        "Remote-Name",
                        "Remote-Email",
                    ],
                    "maxResponseBodySize": 1048576,
                }
            },
        ),
        traefik(
            "Middleware",
            "authelia",
            {
                "chain": {
                    "middlewares": [
                        {"name": "authelia-strip-forwarded-target"},
                        {"name": "authelia-forwardauth"},
                    ]
                }
            },
        ),
        # A TLSOption resolves in the route's namespace: without `modern` here the router
        # never builds and TLS resets.
        traefik(
            "TLSOption",
            "modern",
            {
                "minVersion": "VersionTLS12",
                "cipherSuites": [
                    "TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256",
                    "TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256",
                    "TLS_ECDHE_ECDSA_WITH_AES_256_GCM_SHA384",
                    "TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384",
                    "TLS_ECDHE_ECDSA_WITH_CHACHA20_POLY1305",
                    "TLS_ECDHE_RSA_WITH_CHACHA20_POLY1305",
                ],
            },
        ),
    ]
