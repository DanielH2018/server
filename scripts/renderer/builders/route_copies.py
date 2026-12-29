"""What a route outside `k8s_namespace` names: its Middlewares, its TLSOptions and their CA.

Traefik runs with `allowCrossNamespace` off, so a route cannot borrow another namespace's
Middleware, and a TLSOption resolves in the route's own namespace. A namespace with a route
therefore holds a copy of each one its routes name. The originals live in the traefik and
authelia roles, and a copy can drift from them:
`tests/k8s/edge/test_forwardauth_rebuilds_request_target.py` holds every copy of authelia's
forward-auth pair together, and `tests/k8s/edge/test_public_routes_require_cloudflare_origin_pull.py`
holds each namespace with a public route to its `cloudflare-origin-pull` option. The traefik
role's builder writes the originals through these same functions.
"""

import copy
from pathlib import Path

from lib.role_files import role_file_path
from renderer.builders.role import Context, Manifest

# The TLS floor and ciphers of `modern`, which `cloudflare-origin-pull` shares.
_TLS_FLOOR: Manifest = {
    "minVersion": "VersionTLS12",
    "cipherSuites": [
        "TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256",
        "TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256",
        "TLS_ECDHE_ECDSA_WITH_AES_256_GCM_SHA384",
        "TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384",
        "TLS_ECDHE_ECDSA_WITH_CHACHA20_POLY1305",
        "TLS_ECDHE_RSA_WITH_CHACHA20_POLY1305",
    ],
}
_RATE_LIMIT: Manifest = {"average": 300, "burst": 150, "period": "1m"}


def route_copies(ctx: Context, namespace: str, public: bool) -> list[Manifest]:
    """The Middlewares and TLSOptions that `edge.ingressroutes` names, copied into `namespace`.

    Args:
        ctx: The role's render context.
        namespace: The namespace of the routes.
        public: Whether the namespace holds a public route. One names `rate-limit-proxied`
            and the `cloudflare-origin-pull` option, whose CA `origin_pull_ca_secret`
            writes.
    """

    def traefik(kind: str, name: str, spec: Manifest) -> Manifest:
        return {
            "apiVersion": "traefik.io/v1alpha1",
            "kind": kind,
            "metadata": {"name": name, "namespace": namespace},
            "spec": spec,
        }

    proxied = traefik(
        "Middleware",
        "rate-limit-proxied",
        {
            "rateLimit": {
                **copy.deepcopy(_RATE_LIMIT),
                "sourceCriterion": {"ipStrategy": {"depth": 1}},
            }
        },
    )
    origin_pull = traefik(
        "TLSOption",
        # Not `default`, which Traefik reserves.
        "cloudflare-origin-pull",
        {
            **copy.deepcopy(_TLS_FLOOR),
            "clientAuth": {
                "secretNames": ["cloudflare-origin-pull-ca"],
                # RequireAnyClientCert accepts a self-signed certificate, which is no gate.
                "clientAuthType": "RequireAndVerifyClientCert",
            },
        },
    )
    return [
        traefik("Middleware", "rate-limit", {"rateLimit": copy.deepcopy(_RATE_LIMIT)}),
        *([proxied] if public else []),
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
                        # After forwardAuth, which needs the cookie.
                        {"name": "session-strip"},
                    ]
                }
            },
        ),
        # The prefix covers every cookie name Authelia's session block sets.
        traefik(
            "Middleware",
            "session-strip",
            {"plugin": {"sessionstrip": {"prefix": "authelia_session"}}},
        ),
        # Without `modern` in the route's namespace the router never builds and TLS resets.
        traefik("TLSOption", "modern", copy.deepcopy(_TLS_FLOOR)),
        *([origin_pull] if public else []),
    ]


def origin_pull_ca_secret(ctx: Context, namespace: str) -> Manifest:
    """The CA that the `cloudflare-origin-pull` option in `namespace` verifies a client with.

    The option resolves its Secret in its own namespace. `tls.ca` is the key Traefik's CRD
    provider reads first. A Secret without it builds the option with no CA, which fails
    every handshake on the public names while the traefik pod stays healthy.
    """
    ca = role_file_path(
        Path(ctx["role_path"]), "files/cloudflare-origin-pull-ca.crt", role="traefik"
    ).read_text()
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "cloudflare-origin-pull-ca", "namespace": namespace},
        "type": "Opaque",
        "stringData": {"tls.ca": ca.rstrip() + "\n"},
    }
