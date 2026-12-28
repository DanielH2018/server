"""Rendered-manifest property rows about how a container's image is pulled, and what it needs.

`test_rendered_properties.py` runs these rows beside its own. The rules for what makes a row are in
its docstring.
"""

from functools import cache

from _k8s_render import pod_spec
from _property_table import Property
from _workload_property_rows import POD_KINDS
from lib.estate import shared_vars

_DIGEST = "@sha256:"


def _digest_pinned_containers(role: str, tpl: str, doc: dict):
    if doc.get("kind") not in POD_KINDS:
        return
    spec = pod_spec(doc)
    for container in (spec.get("initContainers") or []) + (
        spec.get("containers") or []
    ):
        if _DIGEST in str(container.get("image", "")):
            yield f"{doc['metadata']['name']}:{container['name']}", container


def _pull_if_not_present_offence(role: str, container: dict) -> str | None:
    policy = container.get("imagePullPolicy")
    if policy == "IfNotPresent":
        return None
    return (
        f"imagePullPolicy is {policy!r} on an immutable image ref, so a restart with the "
        "registry unreachable cannot start the container the node already holds. Add "
        "`imagePullPolicy: IfNotPresent` next to `image:`"
    )


def _containers_with_docker_mods(role: str, tpl: str, doc: dict):
    if doc.get("kind") not in POD_KINDS:
        return
    spec = pod_spec(doc)
    for container in (spec.get("initContainers") or []) + (
        spec.get("containers") or []
    ):
        if any(e["name"] == "DOCKER_MODS" for e in container.get("env") or []):
            yield f"{doc['metadata']['name']}:{container['name']}", container


def _unpinned_mod_offence(role: str, container: dict) -> str | None:
    value = next(e["value"] for e in container["env"] if e["name"] == "DOCKER_MODS")
    unpinned = [mod for mod in value.split("|") if _DIGEST not in mod]
    if not unpinned:
        return None
    return (
        f"DOCKER_MODS names {unpinned!r} without a digest. Pin it as `name:tag@sha256:`"
    )


def _karakeep_app(role: str, tpl: str, doc: dict):
    if role == "karakeep" and doc.get("kind") == "Deployment":
        if doc["metadata"]["name"] == "karakeep":
            yield "karakeep", doc


def _karakeep_env(doc: dict) -> dict[str, str]:
    for c in pod_spec(doc).get("containers", []):
        if c["name"] == "karakeep":
            return {e["name"]: e.get("value", "") for e in c.get("env", [])}
    return {}


def _trusted_origins_offence(role: str, doc: dict) -> str | None:
    env = _karakeep_env(doc)
    raw = env.get("AUTH_TRUSTED_ORIGINS")
    if raw is None:
        return "AUTH_TRUSTED_ORIGINS is unset, so the app trusts upstream's default `*`"
    origins = [o.strip() for o in raw.split(",") if o.strip()]
    if not origins or any("*" in o for o in origins):
        return f"AUTH_TRUSTED_ORIGINS is {raw!r}, which is empty or holds a wildcard"
    own = env.get("NEXTAUTH_URL", "")
    domain = own.removeprefix("https://").partition(".")[2]
    if own not in origins:
        return f"AUTH_TRUSTED_ORIGINS {raw!r} omits NEXTAUTH_URL {own!r}"
    stray = [
        o
        for o in origins
        if not (o.startswith("https://") and o.endswith("." + domain))
    ]
    if stray:
        return f"AUTH_TRUSTED_ORIGINS holds {stray!r}, outside https://*.{domain}"
    return None


@cache
def _cloudflare_ips() -> list[str]:
    return shared_vars()["cloudflare_ips"]


def _pinned_env_offence(role: str, doc: dict) -> str | None:
    env = _karakeep_env(doc)
    if env.get("TRUSTED_PROXIES", "").split(",") != _cloudflare_ips():
        return "TRUSTED_PROXIES is not the cloudflare_ips list, so rate limits key on the edge"
    if env.get("CRAWLER_STORE_SCREENSHOT") != "false":
        return "CRAWLER_STORE_SCREENSHOT is not false, so screenshots join the weekly backup"
    return None


def _karakeep_with_env(env: dict[str, str]) -> dict:
    container = {
        "name": "karakeep",
        "env": [{"name": k, "value": v} for k, v in env.items()],
    }
    return {"spec": {"template": {"spec": {"containers": [container]}}}}


_OWN_URL = "https://karakeep.example.test"
_LOCAL_URL = "https://karakeep.local.example.test"
_PINNED_ENV = {
    "TRUSTED_PROXIES": ",".join(_cloudflare_ips()),
    "CRAWLER_STORE_SCREENSHOT": "false",
}


IMAGE_PROPERTIES = (
    Property(
        name="karakeep-auth-trusted-origins-are-its-own-names",
        reason=(
            "better-auth accepts a sign-in only from NEXTAUTH_URL and AUTH_TRUSTED_ORIGINS, and "
            "upstream defaults the latter to `*`, which trusts whatever address the request "
            "arrived on (packages/shared/config.ts). The Deployment lists the public and "
            "`.local.` names the role routes instead, built from the same variables as "
            "NEXTAUTH_URL (#5781). Each origin must be https and under NEXTAUTH_URL's domain."
        ),
        select=_karakeep_app,
        offence=_trusted_origins_offence,
        red=(
            "karakeep",
            _karakeep_with_env({"NEXTAUTH_URL": _OWN_URL, "AUTH_TRUSTED_ORIGINS": "*"}),
        ),
        more_red=(
            ("karakeep", _karakeep_with_env({"NEXTAUTH_URL": _OWN_URL})),
            (
                "karakeep",
                _karakeep_with_env(
                    {
                        "NEXTAUTH_URL": _OWN_URL,
                        "AUTH_TRUSTED_ORIGINS": f"{_OWN_URL},https://other.invalid",
                    }
                ),
            ),
        ),
        green=(
            "karakeep",
            _karakeep_with_env(
                {
                    "NEXTAUTH_URL": _OWN_URL,
                    "AUTH_TRUSTED_ORIGINS": f"{_OWN_URL},{_LOCAL_URL}",
                }
            ),
        ),
        must_find=frozenset({"karakeep"}),
    ),
    Property(
        name="karakeep-trusts-only-cloudflare-and-stores-no-screenshots",
        reason=(
            "The public /api/trpc/ bypass reaches apiKeys.exchange, which trades a password for "
            "an API key. The app keys its limit on the right-most X-Forwarded-For address "
            "outside TRUSTED_PROXIES (apps/web/server/clientIp.ts). Unset, every client behind "
            "one Cloudflare edge shares one bucket. The operator ruled on 2026-12-03 that "
            "Karakeep takes no screenshots: they sit among the other assets on karakeep-data, "
            "so no mount can keep them out of the weekly backup, and upstream defaults to true."
        ),
        select=_karakeep_app,
        offence=_pinned_env_offence,
        red=(
            "karakeep",
            _karakeep_with_env({**_PINNED_ENV, "TRUSTED_PROXIES": "private"}),
        ),
        more_red=(
            (
                "karakeep",
                _karakeep_with_env({**_PINNED_ENV, "CRAWLER_STORE_SCREENSHOT": "true"}),
            ),
            (
                "karakeep",
                _karakeep_with_env({"TRUSTED_PROXIES": _PINNED_ENV["TRUSTED_PROXIES"]}),
            ),
        ),
        green=("karakeep", _karakeep_with_env(_PINNED_ENV)),
        must_find=frozenset({"karakeep"}),
    ),
    Property(
        name="digest-pinned-images-pull-if-not-present",
        reason=(
            "A digest is immutable, so pulling it again buys nothing. Kubernetes defaults the "
            "policy to `Always` for a `:latest` tag whatever digest follows it, and the API "
            "server applies that default only at CREATE time: a Deployment created as "
            "`:latest@sha256:` keeps `Always` after a retag that leaves the field unset. So the "
            "policy is pinned explicitly on every digest ref, not only on `:latest` ones. "
            "On 2026-10-22 the WAN was down 17:01-18:22 UTC and qbittorrent "
            "(`lscr.io/linuxserver/qbittorrent:latest@sha256:`) restarted into 71 minutes of "
            "ImagePullBackOff with the digest already on the node (#6136). Built images carry no "
            "digest; the renderer's `pull_policy_offences` holds them to `IfNotPresent`."
        ),
        select=_digest_pinned_containers,
        offence=_pull_if_not_present_offence,
        red=(
            "qbittorrent",
            {"image": "lscr.io/linuxserver/qbittorrent:latest@sha256:ab"},
        ),
        green=(
            "qbittorrent",
            {
                "image": "lscr.io/linuxserver/qbittorrent:latest@sha256:ab",
                "imagePullPolicy": "IfNotPresent",
            },
        ),
        more_red=(
            # A versioned tag defaults to IfNotPresent only on create, so it is pinned too.
            ("pihole", {"image": "pihole/pihole:2026.09.0@sha256:ab"}),
            (
                "peanut",
                {
                    "image": "brandawg93/peanut:latest@sha256:ab",
                    "imagePullPolicy": "Always",
                },
            ),
        ),
        # 119 digest-pinned containers render. Close enough to notice a contraction.
        min_matches=115,
        must_find=frozenset(
            {
                "qbittorrent:wireguard",
                "peanut:peanut",
                "cloudflare-ddns-direct:cloudflare-ddns",
            }
        ),
    ),
    Property(
        name="docker-mods-are-pinned-by-digest",
        reason=(
            "A docker mod is code a LinuxServer image downloads at start and copies over its own "
            "root, so it is pinned by digest like the image."
        ),
        select=_containers_with_docker_mods,
        offence=_unpinned_mod_offence,
        red=(
            "qbittorrent",
            {"env": [{"name": "DOCKER_MODS", "value": "linuxserver/mods:some-mod"}]},
        ),
        green=(
            "qbittorrent",
            {
                "env": [
                    {
                        "name": "DOCKER_MODS",
                        "value": "linuxserver/mods:some-mod@sha256:ab",
                    }
                ]
            },
        ),
        min_matches=2,
        must_find=frozenset({"qbittorrent:wireguard", "slskd:wireguard"}),
    ),
)
