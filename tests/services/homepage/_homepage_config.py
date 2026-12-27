"""homepage's app config as the POD receives it, shared by the guards over it.

Every homepage config file reaches the pod as one key of the `homepage-config` Secret, which the
role's builder writes. Rendered, those files are ordinary YAML and JavaScript, so a guard asserts
on the parsed document rather than on template text.

Kept as a `_`-prefixed sibling because pytest prepends a
test's own directory to `sys.path`, so each guard reaches this by bare name without it being
collected as a test itself.
"""

from functools import lru_cache

from lib import yaml_fast
from lib.json_types import as_list, as_object
from _k8s_render import host_context, rendered_role_texts

CONFIG_SECRET = "config-secret.yaml"


@lru_cache(maxsize=1)
def config_files() -> dict[str, str]:
    """Secret key -> file body, for every config file homepage mounts.

    Raises:
        AssertionError: the role no longer renders exactly one `config-secret.yaml`. The
            guards built on this all assert over the files it yields, so an empty mapping
            would pass every one of them while checking nothing.
    """
    found = [
        text
        for _role, template, text in rendered_role_texts("homepage")
        if template == CONFIG_SECRET
    ]
    assert len(found) == 1, (
        f"expected one rendered homepage/{CONFIG_SECRET}, got {len(found)} — "
        "every guard reading homepage's config asserts over an empty mapping without it"
    )
    secret: dict = as_object(yaml_fast.safe_load(found[0]), CONFIG_SECRET)
    assert secret.get("kind") == "Secret", (
        f"homepage/{CONFIG_SECRET} no longer renders a Secret, got {secret.get('kind')!r}"
    )
    return secret["stringData"]


@lru_cache(maxsize=1)
def services_yaml() -> list:
    """The parsed tile list: a list of `{group name: members}` mappings."""
    return as_list(
        yaml_fast.safe_load(config_files()["services.yaml"]), "services.yaml"
    )


def namespace() -> str:
    """`k8s_namespace` at the value the render used, for a guard matching a ClusterIP host."""
    return host_context()["k8s_namespace"]


def domain() -> str:
    """`domain` at the value the render used, for a guard naming a routed hostname."""
    return host_context()["domain"]


def config_urls(node=None) -> set[str]:
    """Every `url` value anywhere in the tile list, however deeply nested.

    Walks the parsed document rather than scanning for `url:` lines, so the calendar widget's
    `integrations[].url` is reached the same way a widget's own `url:` is. Two guards need this
    — one checks what the URLs carry, the other which Services they dial — and a second copy
    would let the two censuses drift apart.
    """
    if node is None:
        node = services_yaml()
    found: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "url" and isinstance(value, str):
                found.add(value)
            else:
                found |= config_urls(value)
    elif isinstance(node, list):
        for item in node:
            found |= config_urls(item)
    return found


def tiles(groups: list | None = None) -> list[tuple[str, dict]]:
    """(tile name, tile body) for every tile in the list, groups flattened.

    homepage nests groups: `Top Row` holds `Services` and `Calendar`, each itself a list of
    tiles, and a tile body is the one mapping under the tile's name. Recursing rather than
    scanning the top level keeps a guard from silently covering only the ungrouped tiles —
    which is where almost every widget on this dashboard lives.
    """
    out: list[tuple[str, dict]] = []
    for entry in services_yaml() if groups is None else groups:
        for name, body in entry.items():
            if isinstance(body, list):
                out.extend(tiles(body))
            elif isinstance(body, dict):
                out.append((name, body))
    return out
