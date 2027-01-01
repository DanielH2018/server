"""traefik's own Middlewares and TLSOptions, which every route names.

Not here: csp-karakeep (karakeep role). No TLSStore: every IngressRoute states its own
tls.domains, so a store's defaultGeneratedCert would be a second source for the SAN set.
"""

import copy
import hashlib
import json

from renderer.builders.role import Context, Manifest

# The Secret that `cloudflare-origin-pull` verifies a client with.
ORIGIN_PULL_CA = "cloudflare-origin-pull-ca"

# A client is the address in this header. Traefik writes it from the connection, and the
# `cloudflare-realip` plugin, first in the https entrypoint's chain, writes the visitor's for a
# Cloudflare connection.
CLIENT = {"requestHeaderName": "X-Real-Ip"}
RATE_LIMIT_PROFILES = [
    # The default per-client budget every route carries.
    ("rate-limit", 300, 150),
    # livesync's replication ceiling (CouchDB sync is extremely chatty — _changes, _revs_diff,
    # _bulk_docs, per-chunk reads; the shared 300/min 429'd a phone mid-pull).
    # Referenced by the file-provider token gate.
    ("rate-limit-public-livesync", 6000, 600),
    # For a page or a caller that asks for many small answers at once, which the default's 150
    # answers with 429. tft-assistant needs the most: up to 580 icons for Set 19, for two readers.
    ("rate-limit-many-files", 3000, 1500),
    # For a page with a login form of its own that anyone may open: the Authelia portal and
    # Jellyfin. Their public routes name `LOGIN_PUBLIC`.
    ("rate-limit-login", 300, 150),
]
# The public login limiter counts an IPv6 network as one client. A provider hands a home a whole
# network, up to a /56, and each device picks its own addresses in it. `ipv6Subnet` needs an
# `ipStrategy`, which finds no address on a direct connection, so no `.local.` route may name it.
LOGIN_PUBLIC = "rate-limit-login-proxied"
# Named by no route; the revision after the one that moved the routes deletes them.
RETIRED = [
    ("rate-limit-proxied", 300, 150),
    ("rate-limit-public-livesync-proxied", 6000, 600),
    ("rate-limit-tft-assistant", 3000, 1500),
    ("rate-limit-tft-assistant-proxied", 3000, 1500),
]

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


def _middleware(ctx: Context, name: str, spec: Manifest) -> Manifest:
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "Middleware",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "spec": spec,
    }


def _tls_options(ctx: Context) -> list[Manifest]:
    """`modern`, which each `.local.` route names, and `cloudflare-origin-pull`, for the public ones."""

    def option(name: str, spec: Manifest) -> Manifest:
        return {**_middleware(ctx, name, spec), "kind": "TLSOption"}

    # Not `default`: Traefik registers that TLSOption globally, not as
    # <namespace>-default@kubernetescrd, so naming it fails with `unknown TLS options`.
    # Referenced by name from every route; test_k8s_manifests_routes.py catches a mismatch.
    return [
        option("modern", copy.deepcopy(_TLS_FLOOR)),
        option(
            "cloudflare-origin-pull",
            {
                **copy.deepcopy(_TLS_FLOOR),
                "clientAuth": {
                    "secretNames": [ORIGIN_PULL_CA],
                    # RequireAnyClientCert accepts a self-signed certificate, which is no gate.
                    "clientAuthType": "RequireAndVerifyClientCert",
                },
            },
        ),
    ]


def _rate_limits(ctx: Context) -> list[Manifest]:
    def limiter(name: str, average: int, burst: int, client: Manifest) -> Manifest:
        limit = {"average": average, "burst": burst, "period": "1m"}
        return _middleware(
            ctx,
            name,
            {"rateLimit": {**limit, "sourceCriterion": copy.deepcopy(client)}},
        )

    profiles = {name: (average, burst) for name, average, burst in RATE_LIMIT_PROFILES}
    network = {"ipStrategy": {"depth": 1, "ipv6Subnet": 56}}
    return [
        *(limiter(*profile, CLIENT) for profile in RATE_LIMIT_PROFILES),
        limiter(LOGIN_PUBLIC, *profiles["rate-limit-login"], network),
        *(limiter(*profile, CLIENT) for profile in RETIRED),
    ]


def edge_middlewares(ctx: Context) -> list[Manifest]:
    """The Middlewares and TLSOptions of the `dynamic.yaml` file, in the order Flux reads them."""
    headers = _middleware(
        ctx,
        "default-headers",
        {
            "headers": {
                "customResponseHeaders": {
                    "Permissions-Policy": "geolocation=(self), microphone=(), camera=(), fullscreen=(self), usb=()"
                    # No global CSP: customResponseHeaders replaces the backend's header and
                    # clobbers per-app CSPs.
                },
                "referrerPolicy": "strict-origin-when-cross-origin",
                "browserXssFilter": True,
                "contentTypeNosniff": True,
                "forceSTSHeader": True,
                "stsIncludeSubdomains": True,
                # No stsPreload: it needs max-age >= 1 year and is hard to reverse across every
                # subdomain.
                "stsSeconds": 15552000,
                "customFrameOptionsValue": "SAMEORIGIN",
                "customRequestHeaders": {"X-Forwarded-Proto": "https"},
            }
        },
    )
    # Attached entrypoint-wide in the static config: no service wants uncompressed HTML/JSON.
    compress = _middleware(
        ctx,
        "compress",
        {
            "compress": {
                # An allow-list: excludedContentTypes matches by equality, so a `video/` prefix
                # excludes nothing and Jellyfin's streams would be gzipped.
                "includedContentTypes": [
                    "text/html",
                    "text/plain",
                    "text/css",
                    "text/javascript",
                    "text/xml",
                    "application/javascript",
                    "application/json",
                    "application/manifest+json",
                    "application/xml",
                    "application/rss+xml",
                    "image/svg+xml",
                ],
                "minResponseBodyBytes": 1024,
            }
        },
    )
    return [
        headers,
        *_rate_limits(ctx),
        compress,
        # The prefix covers every cookie name Authelia's session block sets.
        _middleware(
            ctx,
            "session-strip",
            {"plugin": {"sessionstrip": {"prefix": "authelia_session"}}},
        ),
        *_tls_options(ctx),
        _bouncer(ctx),
        _realip(ctx),
    ]


def _bouncer(ctx: Context) -> Manifest:
    return _middleware(
        ctx,
        "crowdsec",
        {"plugin": {"bouncer": dict(ctx["traefik_k8s_bouncer_settings"])}},
    )


def bouncer_checksum(ctx: Context) -> str:
    """The digest that rolls Traefik when the bouncer's settings change.

    The plugin starts its poll once per process and keeps the settings of that moment, so a
    Middleware edit alone leaves the old `updateMaxFailure` in force.
    """
    settings = json.dumps(_bouncer(ctx)["spec"], sort_keys=True)
    return hashlib.sha256(settings.encode()).hexdigest()


def _realip(ctx: Context) -> Manifest:
    """The Middleware that attributes a Cloudflare request to the client in CF-Connecting-IP.

    X-Forwarded-For and X-Real-Ip become that single address, and other sources pass
    untouched. The https entrypoint chains it first (the static config says why); the plugin
    source is files/cloudflare-realip/cloudflarerealip.go.

    Every rate limit counts by the X-Real-Ip it writes. The bouncer and the public login
    limiter read the rightmost X-Forwarded-For entry, which is the client with or without the
    plugin. A backend sees `client, edge`, so N8N_PROXY_HOPS: 2 still
    resolves the client.
    """
    return _middleware(
        ctx,
        "cloudflare-realip",
        {
            "plugin": {
                ctx["traefik_k8s_realip_plugin_name"]: {
                    "trustedIPs": list(ctx["cloudflare_ips"])
                }
            }
        },
    )
