"""Rendered-manifest property rows about how a container's image is pulled, and what it needs.

`test_rendered_properties.py` runs these rows beside its own. A row lives here only to keep that
file under the test-module length cap; the rules for what makes a row are in its docstring.
"""

from collections.abc import Callable, Iterator
from functools import cache

from _k8s_render import pod_spec
from _property_table import Property
from _workload_property_rows import POD_KINDS
from lib.estate import shared_vars
from renderer.renderer_lib.images import GHCR_REF

_DIGEST = "@sha256:"


def _containers_whose_image(
    doc: dict, matches: Callable[[str], object]
) -> Iterator[tuple[str, dict]]:
    if doc.get("kind") not in POD_KINDS:
        return
    spec = pod_spec(doc)
    for container in (spec.get("initContainers") or []) + (
        spec.get("containers") or []
    ):
        if matches(str(container.get("image", ""))):
            yield f"{doc['metadata']['name']}:{container['name']}", container


def _digest_pinned_containers(role: str, tpl: str, doc: dict):
    yield from _containers_whose_image(doc, lambda image: _DIGEST in image)


def _built_image_containers(role: str, tpl: str, doc: dict):
    yield from _containers_whose_image(doc, GHCR_REF.fullmatch)


def _pull_if_not_present_offence(role: str, container: dict) -> str | None:
    policy = container.get("imagePullPolicy")
    if policy == "IfNotPresent":
        return None
    return (
        f"imagePullPolicy is {policy!r} on an immutable image ref, so a restart with the "
        "registry unreachable cannot start the container the node already holds. Add "
        "`imagePullPolicy: IfNotPresent` next to `image:`"
    )


def _karakeep_app(role: str, tpl: str, doc: dict):
    if role == "karakeep" and doc.get("kind") == "Deployment":
        if doc["metadata"]["name"] == "karakeep":
            yield "karakeep", doc


def _s6_run_offence(role: str, doc: dict) -> str | None:
    spec = pod_spec(doc)
    empty_dirs = {v["name"] for v in spec.get("volumes", []) if "emptyDir" in v}
    for c in spec.get("containers", []):
        if c["name"] == "karakeep":
            for m in c.get("volumeMounts", []):
                if m["mountPath"] == "/run" and m["name"] in empty_dirs:
                    return None
    return (
        "/run is the image's node-owned directory, which s6 cannot chown without CHOWN"
    )


def _karakeep_with_run(volume: dict) -> dict:
    mount = {"name": "karakeep-run", "mountPath": "/run"}
    container = {"name": "karakeep", "volumeMounts": [mount]}
    pod = {"volumes": [volume], "containers": [container]}
    return {"spec": {"template": {"spec": pod}}}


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


def _screenshot_offence(role: str, doc: dict) -> str | None:
    value = _karakeep_env(doc).get("CRAWLER_STORE_SCREENSHOT")
    if value == "false":
        return None
    return (
        f"CRAWLER_STORE_SCREENSHOT is {value!r}; upstream defaults it to true, and every "
        "screenshot lands in karakeep-data's weekly B2 backup"
    )


@cache
def _cloudflare_ips() -> list[str]:
    return shared_vars()["cloudflare_ips"]


def _trusted_proxies_offence(role: str, doc: dict) -> str | None:
    value = _karakeep_env(doc).get("TRUSTED_PROXIES", "")
    if value.split(",") == _cloudflare_ips():
        return None
    return (
        f"TRUSTED_PROXIES is {value!r}, not the cloudflare_ips list, so apiKeys.exchange's "
        "limit keys on a Cloudflare edge address rather than the client"
    )


def _karakeep_with_env(env: dict[str, str]) -> dict:
    container = {
        "name": "karakeep",
        "env": [{"name": k, "value": v} for k, v in env.items()],
    }
    return {"spec": {"template": {"spec": {"containers": [container]}}}}


_OWN_URL = "https://karakeep.example.test"
_LOCAL_URL = "https://karakeep.local.example.test"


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
        name="karakeep-stores-no-screenshots",
        reason=(
            "The operator ruled on 2026-12-03, with the B2 storage cap at 75%, that Karakeep "
            "takes no screenshots. Screenshots sit among the other assets under "
            "`assets/<user>/<asset-id>/` on karakeep-data, so no mount can keep them out of the "
            "weekly backup; not taking them is the only lever. The card falls back to the "
            "page's own preview image."
        ),
        select=_karakeep_app,
        offence=_screenshot_offence,
        red=("karakeep", _karakeep_with_env({})),
        more_red=(
            ("karakeep", _karakeep_with_env({"CRAWLER_STORE_SCREENSHOT": "true"})),
        ),
        green=(
            "karakeep",
            _karakeep_with_env({"CRAWLER_STORE_SCREENSHOT": "false"}),
        ),
        must_find=frozenset({"karakeep"}),
    ),
    Property(
        name="karakeep-trusts-only-cloudflare-as-a-proxy",
        reason=(
            "The public /api/trpc/ bypass reaches apiKeys.exchange, which trades a password for "
            "an API key. A public request arrives with X-Forwarded-For `client, edge`, and the "
            "app keys its limit on the right-most address outside TRUSTED_PROXIES "
            "(apps/web/server/clientIp.ts). Unset, every client behind one Cloudflare edge "
            "shares one bucket."
        ),
        select=_karakeep_app,
        offence=_trusted_proxies_offence,
        red=("karakeep", _karakeep_with_env({})),
        more_red=(("karakeep", _karakeep_with_env({"TRUSTED_PROXIES": "private"})),),
        green=(
            "karakeep",
            _karakeep_with_env({"TRUSTED_PROXIES": ",".join(_cloudflare_ips())}),
        ),
        must_find=frozenset({"karakeep"}),
    ),
    Property(
        name="karakeep-run-is-an-emptydir",
        reason=(
            "karakeep's PID 1 is s6-overlay's /init at uid 0 with every capability dropped. "
            "Since 0.34.0 the image ships /run owned by node (karakeep-app/karakeep#3114), and "
            "s6's preinit chowns /run whenever its owner differs from the container uid. "
            "Without CHOWN that exits 111 before the app starts, which took karakeep down on "
            "2026-10-26 (#6387). A root-owned emptyDir at /run gives preinit nothing to chown."
        ),
        select=_karakeep_app,
        offence=_s6_run_offence,
        red=("karakeep", _karakeep_with_run({"name": "karakeep-run", "hostPath": {}})),
        green=(
            "karakeep",
            _karakeep_with_run({"name": "karakeep-run", "emptyDir": {}}),
        ),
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
            "digest; the `built-images-pull-if-not-present` row holds their content-tag refs to `IfNotPresent`."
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
        # 133 digest-pinned containers render. Close enough to notice a contraction.
        min_matches=120,
        must_find=frozenset(
            {
                "qbittorrent:wireguard",
                "peanut:peanut",
                "cloudflare-ddns-direct:cloudflare-ddns",
            }
        ),
    ),
    Property(
        name="built-images-pull-if-not-present",
        reason=(
            "A built image's ref is `ghcr.io/danielh2018/<name>:sha-<12 hex>`, a content tag "
            "over its build context, so the bytes behind it never change and a cached copy is "
            "always right. `Always` would fail every restart during a GHCR or WAN outage. "
            "The renderer's `pull_policy_offences` refuses it on the bundle, and this row holds "
            "each template to `IfNotPresent` so a reader of the role sees the policy the "
            "cluster runs."
        ),
        select=_built_image_containers,
        offence=_pull_if_not_present_offence,
        red=(
            "nut",
            {
                "image": "ghcr.io/danielh2018/nut:sha-d0a3fa1b70e8",
                "imagePullPolicy": "Always",
            },
        ),
        green=(
            "nut",
            {
                "image": "ghcr.io/danielh2018/nut:sha-d0a3fa1b70e8",
                "imagePullPolicy": "IfNotPresent",
            },
        ),
        more_red=(("nut", {"image": "ghcr.io/danielh2018/nut:sha-d0a3fa1b70e8"}),),
        # 20 built-image containers render across ten roles.
        min_matches=18,
        must_find=frozenset(
            {
                "nut:nut",
                "valheim:mods",
                "karakeep-archive-pruner:archive-pruner",
                "qbittorrent:qbittorrent",
            }
        ),
    ),
)
