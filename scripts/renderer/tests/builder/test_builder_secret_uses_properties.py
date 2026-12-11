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


# A nested unpack's shape: "leaf", or a tuple or a list of shapes.
unpack_shapes = st.recursive(
    st.just("leaf"),
    lambda inner: st.tuples(
        st.sampled_from(["(", "["]), st.lists(inner, min_size=1, max_size=3)
    ),
    max_leaves=8,
)


def _unpack(shape, leaf) -> str:
    """The text of `shape` with `leaf(i)` standing at its i-th leaf, in order."""
    counter = iter(range(100))

    def render(part) -> str:
        if part == "leaf":
            return leaf(next(counter))
        opener, parts = part
        closer = ")" if opener == "(" else "]"
        return f"{opener}{', '.join(map(render, parts))},{closer}"

    return render(shape)


def _leaves(shape) -> int:
    return 1 if shape == "leaf" else sum(_leaves(part) for part in shape[1])


@st.composite
def unpacks(draw):
    """A nested shape, and the leaf that holds the secret and the leaf that is an attribute."""
    shape = draw(unpack_shapes)
    count = _leaves(shape)
    return shape, draw(st.integers(0, count - 1)), draw(st.integers(0, count - 1))


def _unpacking(shape, secret_at, attribute_at, statement) -> ast.Module:
    """A builder that unpacks a secret into `shape`, where `attribute_at` is an attribute.

    `attribute_at` None leaves every leaf a name.
    """
    target = _unpack(shape, lambda i: "box.text" if i == attribute_at else f"name{i}")
    values = _unpack(shape, lambda i: "secret" if i == secret_at else "1")
    source = (
        "from renderer.builders import shapes\n"
        "def manifests(ctx):\n"
        '    secret = ctx["redis_password"]\n'
        "    box = shapes\n"
        f"    {statement.format(target=target, values=values)}\n"
        '    return {"secret.yaml": [1]}\n'
    )
    return ast.parse(source)


# Each stores the unpacked `{values}` into `{target}` on line 5.
UNPACKING_STATEMENTS = [
    "{target} = {values}",
    "for {target} in [{values}]:\n        pass",
    "held = [1 for {target} in [{values}]]",
]


@given(unpacks(), st.sampled_from(UNPACKING_STATEMENTS))
def test_a_secret_unpacked_onto_an_attribute_at_any_depth_is_flagged(unpack, statement):
    shape, secret_at, attribute_at = unpack
    tree = _unpacking(shape, secret_at, attribute_at, statement)
    found = refused_uses(tree, KEYS, ENTRY)
    assert [f.partition(":")[0] for f in found] == ["line 5"]


@given(unpacks(), st.sampled_from(UNPACKING_STATEMENTS))
def test_a_secret_unpacked_into_names_at_any_depth_is_clean(unpack, statement):
    shape, secret_at, _attribute_at = unpack
    tree = _unpacking(shape, secret_at, None, statement)
    assert refused_uses(tree, KEYS, ENTRY) == []
