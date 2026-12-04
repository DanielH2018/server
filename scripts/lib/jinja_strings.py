"""Find the Jinja templates inside a loaded YAML value.

Two readers parse the templates a YAML file carries in its string values:
`home_assistant/validate_ha_config.py` syntax-checks Home Assistant's inline templates, and
`renderer/renderer_lib/var_aliases.py` refuses a vars-file template that names a secret key.
Both walk the loaded value the same way, so the walk lives here.
"""

from collections.abc import Iterator


def jinja_strings(value: object) -> Iterator[str]:
    """Yield every string in `value` that holds `{{` or `{%`, in document order.

    `value` is what a YAML loader returns. The walk descends into mapping values and list
    items; it skips mapping keys and every scalar that is not a string.
    """
    if isinstance(value, str):
        if "{{" in value or "{%" in value:
            yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from jinja_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from jinja_strings(item)
