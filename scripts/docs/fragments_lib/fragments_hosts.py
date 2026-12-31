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


def _valheim_mods() -> tuple[str, list[str]]:
    rows = [
        [f"`{m['name']}`", f"`{m['version']}`"]
        for m in Estate().role_vars(VALHEIM_ROLE)["valheim_k8s_mods"]
    ]
    return _table(["Mod", "Version"], rows), [
        _rel(VALHEIM_ROLE / "defaults" / "main.yml")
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


def render_jellyfin_plugins(plugins: list[dict[str, str]]) -> str:
    """The plugin pins.

    Args:
        plugins: `read_jellyfin_plugins` output.
    """
    rows = [
        [
            p["name"],
            f"`{p['version']}`",
            "—" if p["target_abi"] == "—" else f"`{p['target_abi']}`",
        ]
        for p in plugins
    ]
    return _table(["Plugin", "Pinned version", "`targetAbi`"], rows)


def _jellyfin_plugin_pins() -> tuple[str, list[str]]:
    d = Estate().role_vars(JELLYFIN_ROLE)
    return render_jellyfin_plugins(read_jellyfin_plugins(d)), [
        _rel(JELLYFIN_ROLE / "defaults" / "main.yml")
    ]


# name -> () -> (body, sources). The name is the file stem a page includes.
FRAGMENTS: dict[str, Callable[[], tuple[str, list[str]]]] = {
    "valheim-mods": _valheim_mods,
    "jellyfin-plugin-pins": _jellyfin_plugin_pins,
}
