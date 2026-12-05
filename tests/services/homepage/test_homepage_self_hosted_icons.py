"""Every self-hosted icon a homepage tile names is shipped in the `homepage-icons` ConfigMap.

A tile's `icon: /icons/<name>` is served from the ConfigMap mounted at `/app/public/icons`. A name
the ConfigMap lacks renders the tile's alt text in place of its logo, with no error anywhere.

Run: uv run pytest tests/services/homepage/test_homepage_self_hosted_icons.py
"""

from _homepage_config import services_yaml
from _k8s_render import rendered_texts
from lib import yaml_fast
from lib.json_types import as_object

ICONS_PREFIX = "/icons/"


def _icons(node):
    """Yields every `icon:` value at any depth of the parsed tile list."""
    if isinstance(node, list):
        for item in node:
            yield from _icons(item)
    elif isinstance(node, dict):
        for key, value in node.items():
            if key == "icon" and isinstance(value, str):
                yield value
            else:
                yield from _icons(value)


def _shipped_icons() -> set[str]:
    [text] = [
        text
        for role, template, text in rendered_texts()
        if role == "homepage" and template == "icons-configmap.yaml.j2"
    ]
    configmap: dict = as_object(yaml_fast.safe_load(text), "icons-configmap.yaml")
    return set(configmap["binaryData"])


def test_each_self_hosted_tile_icon_is_a_configmap_key():
    referenced = {
        icon.removeprefix(ICONS_PREFIX)
        for icon in _icons(services_yaml())
        if icon.startswith(ICONS_PREFIX)
    }
    assert referenced, "no tile names a self-hosted icon, so this check reads nothing"
    assert referenced <= _shipped_icons()
