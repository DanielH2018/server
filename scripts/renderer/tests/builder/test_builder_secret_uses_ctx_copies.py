"""The case table for formatters, copies of `ctx` and holders: what `refused_uses` decides.

`SecretRef.__format__("")` gives the value, because an f-string field needs it, so any
formatter that reaches a `SecretRef` hands the plaintext on:
`"{0[redis_password]}".format(dict(ctx)).upper()` returns it uppercased. A formatter is
refused whatever it takes, because a value the check does not track, such as `locals()`,
can still hold one. The one exception is a literal template of bare fields whose every
argument is a literal or a read by a literal key that gives no secret. A copy of `ctx` is
followed into an f-string. A call, a test or a `|` that keeps a holder's items whole passes,
and each sits beside a row that could change one. The table is the specification of the
rule; a change to the check keeps every row green.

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
    "a formatter read from a type's __dict__": (
        'value = str.__dict__["for" + "mat_map"]("{redis_password}", dict(ctx))',
        "__dict__ reads a variable by its name",
    ),
    "format passed as a value": (
        "value = list(map(format, ctx.values()))",
        "a formatter is passed or bound",
    ),
    "string.Formatter().vformat": (
        'value = string.Formatter().vformat("{redis_password}", (), dict(ctx))',
        ".vformat() interpolates",
    ),
    "string.Formatter().format_field": (
        'value = string.Formatter().format_field(ctx[key], "").upper()',
        ".format_field() interpolates",
    ),
}

# A value the check does not track, each fed to a formatter: the formatter is refused alone.
UNTRACKED = {
    "locals()": (
        'pw = ctx["redis_password"]\n    value = "{pw}".format_map(locals()).upper()',
        ".format_map() interpolates",
    ),
    "locals() into a script, encoded": (
        'pw = ctx["redis_password"]\n'
        '    value = base64.b64encode("pass {pw}".format(**locals()).encode()).decode()',
        ".format() interpolates",
    ),
    "a with target": (
        "with contextlib.nullcontext(ctx) as c:\n"
        '        value = "{0[redis_password]}".format(c).upper()',
        ".format() interpolates",
    ),
    "an except target": (
        "try:\n        raise LookupError(ctx)\n    except LookupError as e:\n"
        '        value = "{0[redis_password]}".format(e.args[0]).upper()',
        ".format() interpolates",
    ),
    "a generator's yield": (
        "def gen():\n        yield ctx\n"
        '    value = "{redis_password}".format_map(next(gen())).upper()',
        ".format_map() interpolates",
    ),
    "a frame's locals": (
        'pw = ctx["redis_password"]\n'
        '    value = "{0}".format(sys._getframe().f_locals["pw"]).upper()',
        "f_locals reads a variable by its name",
    ),
    "unwrap()": (
        "from renderer.builders.secret import unwrap\n"
        '    value = "{redis_password}".format_map(unwrap(ctx)).upper()',
        ".format_map() interpolates",
    ),
    "a key that names no secret": (
        'value = SCRIPT.format(puid=ctx["puid"], pgid=ctx["pgid"])',
        ".format() interpolates",
    ),
}

ENTRY_ARGS = (
    "def manifests(*args):\n"
    "    ctx = args[0]\n"
    '    value = "{0[redis_password]}".format(ctx).upper()\n'
    '    return {"secret.yaml": [value]}\n'
)

# The f-strings that the formatter calls of code-server, dri-device-plugin and headlamp became.
PASSED = {
    "a helper's f-string of keys that name no secret": (
        "def seed(puid, pgid):\n"
        '        return f"chown {puid}:{pgid} /keep\\n"\n'
        '    value = seed(ctx["puid"], ctx["pgid"])'
    ),
    "an f-string of each item of a list a literal key reads": (
        "def fetch(plugin):\n"
        '        name, version = plugin["name"], plugin["version"]\n'
        '        prefix = plugin.get("asset_prefix", "")\n'
        '        return f"wget {prefix}{name}-{version}.tgz\\n"\n'
        '    value = "".join(fetch(p) for p in ctx["headlamp_k8s_plugins"])'
    ),
    "% of a key that names no secret": 'value = "%d" % ctx["port"]',
    "a method on a key that names no secret": "value = f\"{ctx['domain']}\".upper()",
    "a method on .get() of a key that names no secret": (
        "value = f\"{ctx.get('domain', 'lan')}\".upper()"
    ),
    "a helper handed ctx": (
        "def host(c):\n        return f\"{c['domain']}\".upper()\n    value = host(ctx)"
    ),
    "a format of literal-key reads in a helper handed a copy of ctx": (
        "def addr(c):\n"
        '        return "{}:{}".format(c["domain"], c["port"])\n'
        "    value = addr(dict(ctx))"
    ),
}

# `held` is a dict a literal key reads a secret from, which no other line changes.
HELD = 'pw = ctx["redis_password"]\n    held = {"name": ctx["domain"], "pw": pw}\n    '

# Each keeps the items of a holder whole, so the secret in it ships unchanged.
HOLDER_PASSED = {
    "a join of a list display": 'value = "\\n".join([f"requirepass {pw}", "port 6379"])',
    "enumerate of a holder": "value = [v for _, v in enumerate(held)]",
    "len of a dict": "value = len(held)",
    "list of a holder": "value = list(held)",
    "copy.deepcopy of a dict display": 'value = copy.deepcopy({"p": pw})',
    "a dict of a dict's sorted items": "value = dict(sorted(held.items()))",
    "a method on a dict's item that a literal key reads": (
        'value = held["name"].lower()'
    ),
    "a dict as a conditional's test": "value = held if held else []",
    "a holder as an operand of |": 'value = held | {"x": 1}',
    "the items of a holder iterated": 'value = [f"{v}" for k, v in held.items()]',
}

# Each sits beside a row of `HOLDER_PASSED` and could change a secret, or reaches one by a
# route the literal-key read cannot see.
HOLDER_REFUSED = {
    "sorted of a secret's characters": (
        'value = sorted([*f"{pw}"])',
        "passed to a call",
    ),
    "len of a secret's characters": ('value = len([*f"{pw}"])', "passed to a call"),
    "a conditional on a secret's characters": (
        'value = 1 if [*f"{pw}"] else 2',
        "sits in a IfExp",
    ),
    "list of text": ('value = list(f"{pw}")', "passed to a call"),
    "sorted of a dict's values": ("value = sorted(held.values())", "passed to a call"),
    "a join of a starred display": (
        'value = "-".join([*f"{pw}"])',
        "passed to a call",
    ),
    "a join of a name": (
        'parts = [f"{pw}"]\n    value = "-".join(parts)',
        "passed to a call",
    ),
    "a method on a join": (
        'value = "\\n".join([f"{pw}"]).upper()',
        "a secret's .upper is read",
    ),
    "dict with a secret keyword": ("value = dict(held, pw=pw)", "passed to a call"),
    "a builtin the module rebinds": (
        'list = str.upper\n    value = list([f"{pw}"])',
        "passed to a call",
    ),
    "a copy function the module replaces": (
        'copy.deepcopy = str.upper\n    value = copy.deepcopy([f"{pw}"])',
        "passed to a call",
    ),
    "a copy function setattr replaces": (
        'setattr(copy, "deepcopy", str.upper)\n    value = copy.deepcopy([f"{pw}"])',
        "passed to a call",
    ),
    "a method on the secret a literal key reads": (
        'value = held["pw"].lower()',
        "a secret's .lower is read",
    ),
    "a method on a key no literal names": (
        "value = held[key].lower()",
        "a secret's .lower is read",
    ),
    "a dict's item stored into": (
        'held["name"] = pw\n    value = held["name"].lower()',
        "a secret's .lower is read",
    ),
    "a dict's item .update() fills": (
        'held.update(name=pw)\n    value = held["name"].lower()',
        "a secret's .lower is read",
    ),
    "a dict's item |= fills": (
        'held |= {"name": pw}\n    value = held["name"].lower()',
        "a secret's .lower is read",
    ),
    "a dict's item stored through an alias": (
        'alias = held\n    alias["name"] = pw\n    value = held["name"].lower()',
        "a secret's .lower is read",
    ),
    "a dict's item a helper stores": (
        'def fill(h):\n        h["name"] = h["pw"]\n    fill(held)\n'
        '    value = held["name"].lower()',
        "a secret's .lower is read",
    ),
    "a dict bound twice": (
        'held = {"name": pw}\n    value = held["name"].lower()',
        "a secret's .lower is read",
    ),
    "a dict a conditional hands on, then stored into": (
        'alias = held if held else {}\n    alias["name"] = pw\n'
        '    value = held["name"].lower()',
        "a secret's .lower is read",
    ),
    "a display under a literal key, stored into": (
        'nested = {"name": {}, "pw": pw}\n    inner = nested["name"]\n'
        '    inner["k"] = pw\n    value = nested["name"]["k"].lower()',
        "a secret's .lower is read",
    ),
    "an operand of | that is text": ('value = held | f"{pw}"', "an operand of BitOr"),
    "a method on an item of a merged holder": (
        'value = (held | {"x": 1})["pw"].upper()',
        "a secret's .upper is read",
    ),
    "a format of a secret a literal key reads": (
        'value = "{}".format(ctx["redis_password"])',
        "passed to a call",
    ),
    "a method on a format of literal-key reads": (
        'value = "{}".format(ctx["domain"]).upper()',
        "a secret's .upper is read",
    ),
    "a format of literal-key reads in an error": (
        "with contextlib.nullcontext(ctx) as c:\n"
        '        raise ValueError("{}".format(c["domain"]))',
        "passed to a call",
    ),
    "a format with a spec": (
        'value = "{:>9}".format(ctx["domain"])',
        ".format() interpolates",
    ),
    "a format with a conversion": (
        'value = "{!r}".format(ctx["domain"])',
        ".format() interpolates",
    ),
}


def _builder(body: str) -> str:
    return (
        "import base64, collections, contextlib, copy, string, sys, types\n"
        "def manifests(ctx):\n"
        '    key = "redis_" + ctx["suffix"]\n'
        f"    {body}\n"
        '    return {"secret.yaml": [value]}\n'
    )


REFUSED = {
    **{
        f"{use} of {copy}": (_builder(body.format(copy=text)), problem)
        for copy, text in COPIES.items()
        for use, (body, problem) in USES.items()
    },
    **{name: (_builder(body), problem) for name, (body, problem) in ROUTES.items()},
    **{
        f"a formatter of {name}": (_builder(body), problem)
        for name, (body, problem) in UNTRACKED.items()
    },
    "a formatter of the entry's *args": (ENTRY_ARGS, ".format() interpolates"),
    **{
        name: (_builder(HELD + body), problem)
        for name, (body, problem) in HOLDER_REFUSED.items()
    },
}


@pytest.mark.parametrize("source, problem", REFUSED.values(), ids=REFUSED.keys())
def test_a_formatter_or_a_copy_of_ctx_that_could_ship_a_secret_is_flagged(
    source, problem
):
    found = refused_uses(ast.parse(source), KEYS, ENTRY)
    assert any(problem in line for line in found), found


@pytest.mark.parametrize("body", PASSED.values(), ids=PASSED.keys())
def test_an_f_string_of_keys_that_name_no_secret_is_clean(body):
    assert refused_uses(ast.parse(_builder(body)), KEYS, ENTRY) == []


@pytest.mark.parametrize("body", HOLDER_PASSED.values(), ids=HOLDER_PASSED.keys())
def test_a_holder_whose_items_are_handed_on_whole_is_clean(body):
    assert refused_uses(ast.parse(_builder(HELD + body)), KEYS, ENTRY) == []


def _library(body: str) -> str:
    return (
        "import collections, copy, types\n"
        "def text(ctx, key):\n"
        f"    {body}\n"
        "    return value\n"
    )


# A library module refuses every formatter, so a copy of a parameter reaches a secret's
# text only through an f-string.
LIBRARY_ROUTES = {
    "a copy bound to a name": 'held = dict(ctx)\n    value = f"{held[key]}".upper()',
    "a copy a helper returns": (
        "def copied(c):\n        return dict(c)\n"
        '    value = f"{copied(ctx)[key]}".upper()'
    ),
    "a copy .update() fills": (
        'held = {}\n    held.update(ctx)\n    value = f"{held[key]}".upper()'
    ),
    "a copy |= fills": 'held = {}\n    held |= ctx\n    value = f"{held[key]}".upper()',
    "a parameter stored under a computed key": (
        'held = {}\n    held[key] = ctx\n    value = f"{held[key][key]}".upper()'
    ),
    "the values of a parameter": 'value = [f"{v}".upper() for v in ctx.values()]',
    "the items of a parameter": 'value = [f"{v}".upper() for _, v in ctx.items()]',
    "a copy read by a key built on a secret": 'value = dict(ctx)[f"{key}"].upper()',
    "a copy an or defaults": 'held = ctx or {}\n    value = f"{held[key]}".upper()',
    "the values of a parameter bound to a name": (
        'held = ctx.values()\n    value = [f"{v}".upper() for v in held]'
    ),
    "the values of a parameter sorted": (
        'value = [f"{v}".upper() for v in sorted(ctx.values())]'
    ),
    "the items of a parameter enumerated": (
        'value = [f"{v}".upper() for _, (k, v) in enumerate(ctx.items())]'
    ),
}

LIBRARY_REFUSED = {
    **{
        f"an f-string of {copy}": _library(USES["an f-string"][0].format(copy=text))
        for copy, text in COPIES.items()
    },
    **{name: _library(body) for name, body in LIBRARY_ROUTES.items()},
}

# A library builds lists of its parameters, and an item of one is no copy of a mapping.
LIBRARY_PASSED = {
    "a list display of parameters": (
        'value = " || ".join(f"<{c}>" for c in [*ctx, *key])'
    ),
    "a list a parameter is appended to": (
        'held = []\n    held.append(ctx)\n    value = " ".join(f"<{c}>" for c in held)'
    ),
    "a parameter an or defaults to a list, sorted": (
        'value = " ".join(f"<{c}>" for c in sorted(ctx or []))'
    ),
}


@pytest.mark.parametrize("source", LIBRARY_REFUSED.values(), ids=LIBRARY_REFUSED.keys())
def test_a_copy_of_a_library_parameter_written_into_text_and_changed_is_flagged(source):
    found = refused_uses(ast.parse(source), KEYS)
    assert any("a secret's .upper is read" in line for line in found), found


@pytest.mark.parametrize("body", LIBRARY_PASSED.values(), ids=LIBRARY_PASSED.keys())
def test_a_list_of_library_parameters_written_into_text_is_clean(body):
    assert refused_uses(ast.parse(_library(body)), KEYS) == []
