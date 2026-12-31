"""Doc fragments for the per-service pin pages.

Each entry in `FRAGMENTS` builds one fragment the way `gen_doc_fragments.py` builds its own:
a reader that parses the tree statically, and a pure renderer from what it returned to
markdown. `gen_doc_fragments.FRAGMENTS` merges this table, prepends the provenance header and
writes the file, so a builder returns only `(body, sources)`.
"""

import re
from collections.abc import Callable
from pathlib import Path as _Path

from lib.estate import Estate
from lib.repo_paths import K8S_ROLES, REPO

VALHEIM_ROLE = K8S_ROLES / "valheim"
JELLYFIN_ROLE = K8S_ROLES / "jellyfin"


def _rel(path: _Path) -> str:
    return path.relative_to(REPO).as_posix()


def _table(header: list[str], rows: list[list[str]]) -> str:
    lines = [
        "| " + " | ".join(header) + " |",
        "|" + "---|" * len(header),
        *("| " + " | ".join(row) + " |" for row in rows),
    ]
    return "\n".join(lines) + "\n"


# valheim-mods

_DISABLED_MOD = re.compile(
    r"^[ ]*#[ ]+-[ ]name:[ ]*(\S+)\s*\n[ ]*#[ ]+version:[ ]*(\S+)", re.M
)


def parse_disabled_mods(text: str) -> list[tuple[str, str]]:
    """The commented-out `- name:` / `version:` mod entries, as `(name, version)`.

    A disabled mod is a YAML comment, so the YAML parser never sees it. Only an entry whose
    `version:` line directly follows its `name:` line counts, which is the shape every
    entry in the file has.
    """
    return [(m[1], m[2]) for m in _DISABLED_MOD.finditer(text)]


def render_valheim_mods(
    live: list[tuple[str, str]], disabled: list[tuple[str, str]]
) -> str:
    """The Valheim mod set, enabled entries first.

    Args:
        live: `(name, version)` for each entry in `valheim_k8s_mods`.
        disabled: `(name, version)` for each commented-out entry.
    """
    rows = [[f"`{n}`", f"`{v}`", "enabled"] for n, v in live]
    rows += [[f"`{n}`", f"`{v}`", "disabled"] for n, v in disabled]
    return _table(["Mod", "Version", "State"], rows)


def _valheim_mods() -> tuple[str, list[str]]:
    defaults = VALHEIM_ROLE / "defaults" / "main.yml"
    live = [
        (str(m["name"]), str(m["version"]))
        for m in Estate().role_vars(VALHEIM_ROLE)["valheim_k8s_mods"]
    ]
    return render_valheim_mods(live, parse_disabled_mods(defaults.read_text())), [
        _rel(defaults)
    ]


# jellyfin-plugin-pins

_PLUGIN_NAMES = {
    "anisync": "Ani-Sync",
    "introskipper": "Intro Skipper",
}
_PLUGIN_VERSION = re.compile(r"^jellyfin_k8s_(\w+?)_version$")


def read_jellyfin_plugins(d: dict) -> list[dict[str, str]]:
    """Every plugin the jellyfin role pins, found by its `jellyfin_k8s_<key>_version` var.

    Args:
        d: the jellyfin role's variables.

    Returns:
        One `{name, version, target_abi}` per plugin in file order; `target_abi` is `—`
        when the role declares no `jellyfin_k8s_<key>_target_abi`.
    """
    plugins = []
    for var, version in d.items():
        match = _PLUGIN_VERSION.match(var)
        if not match:
            continue
        key = match[1]
        plugins.append(
            {
                "name": _PLUGIN_NAMES.get(key, key),
                "version": str(version),
                "target_abi": str(d.get(f"jellyfin_k8s_{key}_target_abi", "—")),
            }
        )
    return plugins


def render_jellyfin_plugins(image: str, plugins: list[dict[str, str]]) -> str:
    """The Jellyfin image tag and the plugin pins.

    Args:
        image: `jellyfin_k8s_image`, a tag with an optional `@sha256:` digest.
        plugins: `read_jellyfin_plugins` output.
    """
    tag = image.split("@")[0]
    rows = [
        [
            p["name"],
            f"`{p['version']}`",
            "—" if p["target_abi"] == "—" else f"`{p['target_abi']}`",
        ]
        for p in plugins
    ]
    return f"Jellyfin image (`jellyfin_k8s_image`): `{tag}`.\n\n" + _table(
        ["Plugin", "Pinned version", "`targetAbi`"], rows
    )


def _jellyfin_plugin_pins() -> tuple[str, list[str]]:
    d = Estate().role_vars(JELLYFIN_ROLE)
    return render_jellyfin_plugins(d["jellyfin_k8s_image"], read_jellyfin_plugins(d)), [
        _rel(JELLYFIN_ROLE / "defaults" / "main.yml")
    ]


# name -> () -> (body, sources). The name is the file stem a page includes.
FRAGMENTS: dict[str, Callable[[], tuple[str, list[str]]]] = {
    "valheim-mods": _valheim_mods,
    "jellyfin-plugin-pins": _jellyfin_plugin_pins,
}
