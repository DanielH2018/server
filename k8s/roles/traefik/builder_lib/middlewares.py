"""traefik's own Middlewares and TLSOptions, which every watched namespace's routes name.

Not here: csp-karakeep (karakeep role). No TLSStore: every IngressRoute states its own
tls.domains, so a store's defaultGeneratedCert would be a second source for the SAN set.
"""

import hashlib
import json

from renderer.builders.role import Context, Manifest
from renderer.builders.route_copies import route_copies

# Two keyings per profile: plain keys on the remote address (`.local.` hosts, direct), `-proxied`
# on XFF depth 1 (public, via Cloudflare); test_rate_limit_keys_on_the_client.py forbids mixing.
RATE_LIMIT_PROFILES = [
    # The default per-client budget every route carries.
    ("rate-limit", 300, 150),
    # livesync's replication ceiling (CouchDB sync is extremely chatty — _changes, _revs_diff,
    # _bulk_docs, per-chunk reads; the shared 300/min 429'd a phone mid-pull).
    # Referenced by the file-provider token gate.
    ("rate-limit-public-livesync", 6000, 600),
    # For a page that fetches many small files at once, which the default's 150 answers with 429:
    # tft-assistant and tft-dev (up to 580 icons for Set 19, and the burst covers two such readers),
    # home-assistant (one page load's scripts and icons) and texbrain (about 5,000 TeX files for
    # offline use, about 28 a second). Each of those builders attaches it.
    ("rate-limit-tft-assistant", 3000, 1500),
    # For a page with a login form of its own that anyone may open: the Authelia portal and
    # Jellyfin.
    ("rate-limit-login", 300, 150),
]
# The profiles whose public limiter counts an IPv6 network of this prefix length as one client. A
# provider hands a home a whole network, up to a /56, and each device picks its own addresses in it.
_IPV6_SUBNETS = {"rate-limit-login": 56}


def _middleware(ctx: Context, name: str, spec: Manifest) -> Manifest:
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "Middleware",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "spec": spec,
    }


def _copy(ctx: Context, kind: str, name: str) -> Manifest:
    """The `name` object of `route_copies`, which writes one in the role's own namespace too."""
    (found,) = [
        d
        for d in route_copies(ctx, ctx["k8s_namespace"], True)
        if d["kind"] == kind and d["metadata"]["name"] == name
    ]
    return found


def _rate_limits(ctx: Context) -> list[Manifest]:
    documents = []
    for name, average, burst in RATE_LIMIT_PROFILES:
        for suffix in ("", "-proxied"):
            limit: Manifest = {"average": average, "burst": burst, "period": "1m"}
            if suffix:
                strategy = {"depth": 1}
                if name in _IPV6_SUBNETS:
                    strategy["ipv6Subnet"] = _IPV6_SUBNETS[name]
                limit["sourceCriterion"] = {"ipStrategy": strategy}
            documents.append(_middleware(ctx, name + suffix, {"rateLimit": limit}))
    return documents


def edge_middlewares(ctx: Context, with_crowdsec: bool) -> list[Manifest]:
    """The Middlewares and TLSOptions of the `dynamic.yaml` file, in the order Flux reads them.

    Args:
        ctx: The role's render context.
        with_crowdsec: Whether the bouncer and the real-IP plugin run, which adds their two
            Middlewares.
    """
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
    documents = [
        headers,
        *_rate_limits(ctx),
        compress,
        _copy(ctx, "Middleware", "session-strip"),
        # Not `default`: Traefik registers that TLSOption globally, not as
        # <namespace>-default@kubernetescrd, so naming it fails with `unknown TLS options`.
        # Referenced by name from every route; test_k8s_manifests_routes.py catches a mismatch.
        _copy(ctx, "TLSOption", "modern"),
        _copy(ctx, "TLSOption", "cloudflare-origin-pull"),
    ]
    if with_crowdsec:
        documents += [_bouncer(ctx), _realip(ctx)]
    return documents


def _bouncer(ctx: Context) -> Manifest:
    # The key is a file path, not inline: a Middleware CRD is readable by the read-only
    # kubeconfig, so an inline crowdsecLapiKey would expose the ban-management API.
    return _middleware(
        ctx,
        "crowdsec",
        {
            "plugin": {
                "bouncer": {
                    "enabled": True,
                    "crowdsecLapiKeyFile": "/secrets/crowdsec/lapi_key",
                    "crowdsecLapiHost": f"crowdsec:{ctx['crowdsec_k8s_lapi_port']}",
                    "crowdsecMode": "stream",
                    "updateIntervalSeconds": 60,
                    # DECIDED: a dead LAPI turns into a blanket 403 after an hour, so the pages used for
                    # the repair stay up. The default 0 closes at one missed poll, which every roll
                    # causes, and -1 never closes.
                    "updateMaxFailure": 59,
                    # DECIDED: no usage-metrics ticker. Nothing here reads the bouncer's usage
                    # metrics, and 0 is the value that starts no ticker.
                    "metricsUpdateIntervalSeconds": 0,
                    # AppSec: inline WAF that blocks a first-hit payload, unlike the reactive
                    # stream ban-list. UnreachableBlock false fails open so an appsec outage
                    # cannot take down the edge.
                    "crowdsecAppsecEnabled": True,
                    "crowdsecAppsecHost": f"crowdsec:{ctx['crowdsec_k8s_appsec_port']}",
                    "crowdsecAppsecUnreachableBlock": False,
                    # Each request waits for its AppSec answer. Unset, the wait is the plugin's
                    # httpTimeoutSeconds, 10 s. The stream poll keeps that longer limit.
                    "crowdsecAppsecTimeoutMilliseconds": 500,
                }
            }
        },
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

    After it, the rightmost-entry consumers are unchanged: the bouncer and the `-proxied`
    limiters' `depth: 1` read the client either way, since Cloudflare's appended entry was
    already the rightmost one. A backend sees `client, edge`, so N8N_PROXY_HOPS: 2 still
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
