"""Census rows over three tracked config files, each judged property by property.

`test_census_rows_roles.py` runs them. The files are blackbox.yml and the jellyfin role's
defaults; `_secrets_config_rows.py` holds the secrets-scanning configs. A
row parses its file in its offence. Its red half is a small document, or the real file with
one property broken (`_Edited`).
"""

import re

import yaml
from _helpers import REPO, image_tag
from _row_table import Census, Subject
from lib import yaml_fast
from lib.json_types import as_object
from services.jellyfin._jellyfin_plugins import padded, version_tuple


class _Edited(Subject):
    """The real file with one substring replaced, so a red subject follows the file's shape."""

    def __init__(self, rel: str, before: str, after: str):
        super().__init__(rel)
        self._edit = (before, after)

    @property
    def text(self) -> str:
        before, after = self._edit
        original = (REPO / self.rel).read_text()
        if before not in original:
            raise AssertionError(
                f"{self.rel} no longer holds {before!r}: fix the red subject"
            )
        return original.replace(before, after, 1)


def _yaml(subject: Subject) -> dict:
    return as_object(yaml_fast.safe_load(subject.text), subject.rel)


BLACKBOX = "k8s/roles/blackbox-exporter/files/blackbox.yml"
_INGRESS_MODULES = frozenset(
    {"http_2xx", "http_sso_302", "http_401", "http_body_OK", "http_body_ok"}
)


def _http_modules(subject: Subject) -> dict[str, dict]:
    modules = (_yaml(subject).get("modules") or {}).items()
    return {name: module for name, module in modules if module.get("prober") == "http"}


def _blackbox(
    *, accept: str | None = "*/*", ip: str = "ip4", skip: str = ""
) -> Subject:
    http = {
        "preferred_ip_protocol": ip,
        **({"headers": {"Accept": accept}} if accept else {}),
    }
    modules = {
        name: {"prober": "http", "http": http} for name in _INGRESS_MODULES - {skip}
    }
    return Subject(BLACKBOX, yaml.safe_dump({"modules": modules}))


def _http_module_problems(subject: Subject) -> list[str]:
    modules = _http_modules(subject)
    problems = [
        f"no http module {name}" for name in sorted(_INGRESS_MODULES - modules.keys())
    ]
    problems += [
        f"{name} does not send Accept: */*"
        for name, module in sorted(modules.items())
        if ((module.get("http") or {}).get("headers") or {}).get("Accept") != "*/*"
    ]
    ip = modules.get("http_2xx", {}).get("http", {}).get("preferred_ip_protocol")
    return problems + [f"http_2xx prefers {ip}"] * (ip != "ip4")


JELLYFIN_DEFAULTS = "k8s/roles/jellyfin/defaults/main.yml"
_ABI_VAR = re.compile(r"^jellyfin_k8s_(?P<plugin>[a-z0-9]+)_target_abi$")
# ani-sync declares no `_target_abi` var: its ABI leads its release asset's filename.
_ABI_PLUGINS = frozenset({"anisync", "introskipper"})
_ABI_EDIT = (
    'jellyfin_k8s_introskipper_target_abi: "12.4.0.0"',
    'jellyfin_k8s_introskipper_target_abi: "12.5.0.0"',
)


def _version(text: str) -> tuple[int, ...]:
    """`version_tuple` of `text`, padded to the four parts of a plugin's targetAbi."""
    return padded(version_tuple(text, text), (0, 0, 0, 0))[0]


def _declared_abis(defaults: dict) -> dict[str, tuple[int, ...]]:
    found = {
        match["plugin"]: _version(str(value))
        for name, value in defaults.items()
        if (match := _ABI_VAR.match(name))
    }
    if url := defaults.get("jellyfin_k8s_anisync_url"):
        found["anisync"] = _version(url.rsplit("/", 1)[-1])
    return found


def _plugins_newer_than_image(subject: Subject) -> list[str]:
    defaults = _yaml(subject)
    image = defaults["jellyfin_k8s_image"]
    server = _version(image_tag(image))
    abis = _declared_abis(defaults)
    # A renamed var would otherwise shrink the census and leave its plugin unjudged.
    problems = [
        f"no targetAbi found for {plugin}"
        for plugin in sorted(_ABI_PLUGINS - abis.keys())
    ]
    return problems + [
        f"{plugin} targets {'.'.join(map(str, abi))}, newer than {image}"
        for plugin, abi in abis.items()
        if abi > server
    ]


def _abi_floor_holders_differ(subject: Subject) -> list[str]:
    abis = _declared_abis(_yaml(subject))
    floor = max(abis.values())
    holders = sorted(plugin for plugin, abi in abis.items() if abi == floor)
    return (
        []
        if holders == ["anisync", "introskipper"]
        else [f"floor {floor} is held by {holders}"]
    )


CONFIG_FILE_ROWS = (
    Census(
        name="blackbox-exporter-http-modules-send-accept-any",
        reason=(
            "Authelia answers an SSO-gated name with 302 only when the request's Accept header "
            "admits it, and with 401 when the request carries none. blackbox_exporter sends no "
            "Accept unless a module sets one, and Go's net/http adds none. The ingress probes count "
            "that 302 as up, so a module that lost its `headers` reads every SSO target as down "
            "(ADR-0026). The probe jobs name five http modules, so each must be there. "
            "`http_2xx` prefers `ip4`, because the cluster has no IPv6 route and a dual-stack "
            "name's AAAA record fails the probe."
        ),
        files=lambda: [BLACKBOX],
        offence=_http_module_problems,
        red=(
            _blackbox(accept=None),
            _blackbox(accept="text/html"),
            _blackbox(skip="http_sso_302"),
            _blackbox(ip="ip6"),
        ),
        green=(_blackbox(),),
    ),
    Census(
        name="jellyfin-image-satisfies-every-plugin-target-abi",
        reason=(
            "`jellyfin_k8s_image` must satisfy the targetAbi of every plugin the role installs, "
            "found by globbing the vars so a plugin added without its own guard is covered. The "
            "installed plugins are named, so a renamed var fails here. "
            "Jellyfin's loader rejects a plugin built for a newer server without logging a "
            "failure. The directory stays on disk, `GET /Plugins` omits it and the rollout stays "
            "green, so nobody notices the plugin is gone. Raise the image, or take a release on "
            "the line the image satisfies."
        ),
        files=lambda: [JELLYFIN_DEFAULTS],
        offence=_plugins_newer_than_image,
        red=(
            _Edited(JELLYFIN_DEFAULTS, *_ABI_EDIT),
            _Edited(JELLYFIN_DEFAULTS, "jellyfin:12.4ubu2604", "jellyfin:12.3ubu2604"),
            _Edited(
                JELLYFIN_DEFAULTS,
                "jellyfin_k8s_introskipper_target_abi:",
                "jellyfin_k8s_introskipper_abi_target:",
            ),
        ),
        green=(Subject(JELLYFIN_DEFAULTS),),
    ),
    Census(
        name="jellyfin-binding-abi-floor-is-held-by-anisync-and-introskipper",
        reason=(
            "The image cannot move to a new Jellyfin line until every installed plugin has a "
            "release for that ABI, so the binding constraint is the `max` over the declared "
            "targetAbi values. ani-sync and Intro Skipper hold it at 12.4.0.0. The role's "
            "CLAUDE.md states that in its *At a glance* section. When a plugin bump moves the "
            "floor, update that sentence and this row together."
        ),
        files=lambda: [JELLYFIN_DEFAULTS],
        offence=_abi_floor_holders_differ,
        red=(_Edited(JELLYFIN_DEFAULTS, *_ABI_EDIT),),
        green=(Subject(JELLYFIN_DEFAULTS),),
    ),
)
