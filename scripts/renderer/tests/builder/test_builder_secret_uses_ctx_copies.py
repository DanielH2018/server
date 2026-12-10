"""The case table for a copy of `ctx`: what `refused_uses` must refuse and what it must pass.

`SecretRef.__format__("")` gives the value, because an f-string field needs it, so any
formatter that reaches a `SecretRef` inside a copy of `ctx` hands the plaintext on:
`"{0[redis_password]}".format(dict(ctx)).upper()` returns it uppercased. The table is the
specification of the rule; a change to the check keeps every row green.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_secret_uses_ctx_copies.py
"""

import ast

import pytest

from renderer.builders.role import ENTRY
from renderer.builders.secret_uses import refused_uses

KEYS = {"redis_password"}

COPIES = {
    "dict()": "dict(ctx)",
    ".copy()": "ctx.copy()",
    "a comprehension over .items()": "{k: v for k, v in ctx.items()}",
    "copy.copy()": "copy.copy(ctx)",
    "** into a call": "dict(**ctx)",
    "** into a display": "{**ctx}",
    "ChainMap": "collections.ChainMap(ctx)",
    "MappingProxyType": "types.MappingProxyType(ctx)",
}

# `{copy}` is a copy of `ctx`, and `key` a key the check cannot read.
USES = {
    ".format": (
        'value = "{{0[redis_password]}}".format({copy})',
        ".format() interpolates",
    ),
    ".format_map": (
        'value = "{{redis_password}}".format_map({copy})',
        ".format_map() interpolates",
    ),
    "%": ('value = "%(redis_password)s" % {copy}', "% interpolates"),
    "an f-string": (
        'value = f"{{({copy})[key]}}".upper()',
        "a secret's .upper is read",
    ),
    "format()": ("value = format(({copy})[key])", "format() interpolates"),
}

ROUTES = {
    "a copy bound to a name": (
        'held = dict(ctx)\n    value = f"{held[key]}".upper()',
        "a secret's .upper is read",
    ),
    "a copy a helper returns": (
        "def copied(c):\n        return dict(c)\n"
        '    value = "{0[redis_password]}".format(copied(ctx))',
        ".format() interpolates",
    ),
    "a copy .update() fills": (
        'held = {}\n    held.update(ctx)\n    value = "{redis_password}".format_map(held)',
        ".format_map() interpolates",
    ),
    "a copy stored under a key": (
        'held = {}\n    held["all"] = ctx\n    value = f"{held[\'all\'][key]}".upper()',
        "a secret's .upper is read",
    ),
    "a copy nested in a display": (
        "value = f\"{ {'all': ctx}['all'][key]}\".upper()",
        "a secret's .upper is read",
    ),
    "a copy nested by a call": (
        "value = f\"{dict(all=ctx)['all'][key]}\".upper()",
        "a secret's .upper is read",
    ),
    "the values of ctx": (
        'value = [f"{v}".upper() for v in ctx.values()]',
        "a secret's .upper is read",
    ),
    "** into .format": (
        'value = "{redis_password}".format(**ctx)',
        ".format() interpolates",
    ),
    "** into a helper": (
        "def text(redis_password, **rest):\n"
        '        return f"{redis_password}".upper()\n'
        "    value = text(**ctx)",
        "a secret's .upper is read",
    ),
    "a bound .format": (
        'fill = "{0[redis_password]}".format\n    value = fill(dict(ctx))',
        "a formatter is passed or bound",
    ),
    "a formatter named by a string": (
        'value = getattr("{0[redis_password]}", "format")(dict(ctx))',
        "a formatter is passed or bound",
    ),
    "format passed as a value": (
        "value = list(map(format, ctx.values()))",
        "a formatter is passed or bound",
    ),
    "string.Formatter().vformat": (
        'value = string.Formatter().vformat("{redis_password}", (), dict(ctx))',
        ".vformat() interpolates",
    ),
}

REFUSED = {
    **{
        f"{use} of {copy}": (body.format(copy=text), problem)
        for copy, text in COPIES.items()
        for use, (body, problem) in USES.items()
    },
    **ROUTES,
}

# The formatter calls of the roles on master, which read only keys that name no secret.
PASSED = {
    "code-server's seed script": (
        'value = SEED_SCRIPT.format(puid=ctx["puid"], pgid=ctx["pgid"])'
    ),
    "dri-device-plugin's device": (
        'value = DEVICE.format(count=ctx["dri_device_plugin_count"])'
    ),
    "headlamp's plugin fetch": (
        'plugins = ctx["headlamp_k8s_plugins"]\n'
        '    value = "".join(\n'
        '        FETCH_PLUGIN.format(**{"asset_prefix": "", **plugin})\n'
        "        for plugin in plugins\n"
        "    )"
    ),
    "% of a key that names no secret": 'value = "%d" % ctx["port"]',
    "a method on a key that names no secret": "value = f\"{ctx['domain']}\".upper()",
    "a method on .get() of a key that names no secret": (
        "value = f\"{ctx.get('domain', 'lan')}\".upper()"
    ),
    "a helper handed ctx": (
        "def host(c):\n        return f\"{c['domain']}\".upper()\n    value = host(ctx)"
    ),
}


def _builder(body: str) -> ast.Module:
    return ast.parse(
        "import collections, copy, string, types\n"
        "def manifests(ctx):\n"
        '    key = "redis_" + ctx["suffix"]\n'
        f"    {body}\n"
        '    return {"secret.yaml": [value]}\n'
    )


@pytest.mark.parametrize("body, problem", REFUSED.values(), ids=REFUSED.keys())
def test_a_copy_of_ctx_that_reaches_a_formatter_is_flagged(body, problem):
    found = refused_uses(_builder(body), KEYS, ENTRY)
    assert any(problem in line for line in found), found


@pytest.mark.parametrize("body", PASSED.values(), ids=PASSED.keys())
def test_a_formatter_of_keys_that_name_no_secret_is_clean(body):
    assert refused_uses(_builder(body), KEYS, ENTRY) == []
