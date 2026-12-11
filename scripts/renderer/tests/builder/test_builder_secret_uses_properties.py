"""However a secret travels through a builder, `refused_uses` follows it to where it lands.

Each example carries a secret from its `ctx` read through a generated chain of the routes
the check tracks: a name, a starred name, an f-string, a holder and back out, a function of
the module and its `*args` and `**kwargs`, a comprehension, a conditional, a `match` capture. The oracle is the construction: the chain ends either in a
position that ships the value unchanged, which must be clean, or in one that could change it,
which must be refused on that line. A library function's examples start instead from text
an f-string wrote a read of a parameter into, since a library module is checked with every
parameter standing for a secret. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_secret_uses_properties.py
"""

import ast

from hypothesis import given
from hypothesis import strategies as st

from renderer.builders.role import ENTRY
from renderer.builders.secret_uses import refused_uses

KEYS = {"redis_password"}

# Each route binds `{new}` to the secret that `{old}` carries. `{i}` keeps helper names apart.
ROUTES = [
    "{new} = {old}",
    '{new} = f"<{{{old}}}>"',
    "{new}, spare{i} = {old}, 1",
    '{new} = {old} if ctx["lever"] else {old}',
    'held{i} = {{"k": {old}}}\n{new} = held{i}["k"]',
    'held{i} = {{}}\nheld{i}["k"] = {old}\n{new} = held{i}["k"]',
    "held{i} = []\nheld{i}.append({old})\n{new} = held{i}[0]",
    "held{i} = [{old}]\nfor item{i} in held{i}:\n    {new} = item{i}",
    "{new} = [each for each in [{old}]][0]",
    "{new} = shapes.url({old})",
    (
        "held{i} = []\ndef fill{i}():\n    held{i}.append({old})\n"
        "fill{i}()\n{new} = held{i}[0]"
    ),
    "def through{i}(given):\n    return given\n{new} = through{i}({old})",
    "def spread{i}(given):\n    return given\n{new} = spread{i}(*[{old}])",
    'def wrap{i}(given):\n    return {{"k": given}}\n{new} = wrap{i}({old})["k"]',
    "spare{i}, *rest{i} = [1, {old}]\n{new} = rest{i}[0]",
    "spare{i}, {new} = *[1, {old}], *[]",
    "def gather{i}(first, *given):\n    return given[0]\n{new} = gather{i}(1, {old})",
    'def named{i}(**given):\n    return given["k"]\n{new} = named{i}(k={old})',
    "def after{i}(first, second):\n    return second\n{new} = after{i}(*[1], {old})",
    'match {{"k": {old}}}:\n    case {{"k": {new}}}:\n        pass',
    "match [1, {old}]:\n    case [_, *rest{i}]:\n        {new} = rest{i}[0]",
    "match [{old}]:\n    case [{new}] | [{new}, _]:\n        pass",
]

SHIPS_UNCHANGED = [
    "value = {name}",
    'value = {{"password": {name}}}',
    'value = f"requirepass {{{name}}}"',
    'value = ["--password", {name}]',
    "value = shapes.env({name})",
]

COULD_CHANGE = [
    "value = {name}.upper()",
    "value = {name}[1:]",
    'value = "prefix" + {name}',
    'value = "%s" % {name}',
    "value = {name} * 2",
    "value = str({name})",
    "value = len({name})",
    "value = sorted({name})",
    'value = "{{}}".format({name})',
    "value = format({name})",
    'value = f"{{{name}!r}}"',
    'value = f"{{{name}:>40}}"',
    'value = {name} == "x"',
    "value = [char for char in {name}]",
    "value = bytes({name}, 'utf-8')",
]


def _builder(routes: list[str], ending: str) -> tuple[ast.Module, int]:
    """A builder whose secret takes `routes` and lands in `ending`, and the ending's line."""
    lines = ['v0 = ctx["redis_password"]']
    for i, route in enumerate(routes):
        lines += route.format(old=f"v{i}", new=f"v{i + 1}", i=i).splitlines()
    lines.append(ending.format(name=f"v{len(routes)}"))
    body = "".join(f"    {line}\n" for line in lines)
    source = (
        "from renderer.builders import shapes\n"
        "def manifests(ctx):\n"
        f"{body}"
        '    return {"secret.yaml": [value]}\n'
    )
    return ast.parse(source), 2 + len(lines)


# Each binds `{new}` to a copy of the mapping `{old}`, whose keys may name a secret.
COPY_ROUTES = [
    "{new} = dict({old})",
    "{new} = {old}.copy()",
    "{new} = {{**{old}}}",
    "{new} = {{k: v for k, v in {old}.items()}}",
    "{new} = copy.copy({old})",
    "held{i} = {{}}\nheld{i}.update({old})\n{new} = held{i}",
    'held{i} = {{"all": {old}}}\n{new} = held{i}["all"]',
    "def through{i}(given):\n    return dict(given)\n{new} = through{i}({old})",
]

# `key` is a key the check cannot read.
COPY_ENDINGS = [
    'value = "{{0[redis_password]}}".format({name})',
    'value = "{{redis_password}}".format_map({name})',
    'value = f"{{{name}[key]}}".upper()',
    "value = format({name}[key])",
    'value = "%(redis_password)s" % {name}',
    'value = string.Formatter().format_field({name}[key], "").upper()',
]

routes = st.lists(st.sampled_from(ROUTES), max_size=6)


# Each import, and the dotted path that reaches `payload` through it.
PAYLOAD_IMPORTS = [
    ("from renderer.builders.payload import payload", "payload"),
    ("from renderer.builders.payload import payload as text", "text"),
    ("from renderer.builders import payload", "payload.payload"),
    ("from renderer import builders", "builders.payload.payload"),
    ("import renderer.builders.payload", "renderer.builders.payload.payload"),
    ("import renderer.builders.payload as rendered", "rendered.payload"),
]


@given(st.sampled_from(PAYLOAD_IMPORTS), st.integers(1, 4))
def test_a_bound_prefix_of_a_path_to_payload_is_flagged(imported, cut):
    statement, path = imported
    parts = path.split(".")
    bound, rest = ".".join(parts[:cut]), "".join(f".{p}" for p in parts[cut:])
    source = (
        f"{statement}\n"
        "def manifests(ctx):\n"
        f"    alias = {bound}\n"
        f'    value = alias{rest}(ctx, "a.j2").upper()\n'
        '    return {"secret.yaml": [value]}\n'
    )
    assert (
        "line 3: a library function or module is passed or bound, where the check "
        "cannot follow its call"
    ) in refused_uses(ast.parse(source), KEYS, ENTRY), source


@given(st.lists(st.sampled_from(COPY_ROUTES), min_size=1, max_size=5))
def test_a_copy_of_ctx_that_reaches_a_formatter_is_flagged(copies):
    lines = ['key = "redis_" + ctx["suffix"]', "v0 = ctx"]
    for i, route in enumerate(copies):
        lines += route.format(old=f"v{i}", new=f"v{i + 1}", i=i).splitlines()
    body = "".join(f"    {line}\n" for line in lines)
    for ending in COPY_ENDINGS:
        source = (
            "import copy, string\n"
            "def manifests(ctx):\n"
            f"{body}"
            f"    {ending.format(name=f'v{len(copies)}')}\n"
            '    return {"secret.yaml": [value]}\n'
        )
        assert refused_uses(ast.parse(source), KEYS, ENTRY), source


@given(routes, st.sampled_from(SHIPS_UNCHANGED))
def test_a_secret_that_lands_where_it_ships_unchanged_is_clean(routes, ending):
    tree, _line = _builder(routes, ending)
    assert refused_uses(tree, KEYS, ENTRY) == []


@given(routes, st.sampled_from(COULD_CHANGE))
def test_a_secret_that_lands_where_it_could_change_is_flagged(routes, ending):
    tree, line = _builder(routes, ending)
    assert [found.partition(":")[0] for found in refused_uses(tree, KEYS, ENTRY)] == [
        f"line {line}"
    ]


# Each reads from a library function's parameter a value the role may have made a secret.
library_reads = st.one_of(
    st.integers(-3, 3).map(lambda index: f"parts[{index}]"),
    st.sampled_from(["data", "data[key]", "data.get(key)", "data[0]", "data[key][1]"]),
)


def _library(read: str, routes: list[str], ending: str) -> tuple[ast.Module, int]:
    """A library function that writes `read` into text, then as `_builder` does."""
    lines = [f'v0 = f"<{{{read}}}>"']
    for i, route in enumerate(routes):
        lines += route.format(old=f"v{i}", new=f"v{i + 1}", i=i).splitlines()
    lines.append(ending.format(name=f"v{len(routes)}"))
    body = "".join(f"    {line}\n" for line in lines)
    source = (
        "from renderer.builders import shapes\n"
        "def opaque(data, key, *parts):\n"
        f"{body}"
        "    return value\n"
    )
    return ast.parse(source), 2 + len(lines)


@given(library_reads, routes, st.sampled_from(SHIPS_UNCHANGED))
def test_a_library_secret_that_lands_where_it_ships_unchanged_is_clean(
    read, routes, ending
):
    tree, _line = _library(read, routes, ending)
    assert refused_uses(tree, KEYS) == []


@given(library_reads, routes, st.sampled_from(COULD_CHANGE))
def test_a_library_secret_that_lands_where_it_could_change_is_flagged(
    read, routes, ending
):
    tree, line = _library(read, routes, ending)
    assert [found.partition(":")[0] for found in refused_uses(tree, KEYS)] == [
        f"line {line}"
    ]
