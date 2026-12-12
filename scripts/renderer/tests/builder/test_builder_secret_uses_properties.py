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
    'value = "\\n".join([f"requirepass {{{name}}}", "port 6379"])',
    "value = list([{name}, 1])",
    "value = [each for _, each in enumerate([{name}])]",
    'value = len({{"password": {name}}})',
    'value = dict(sorted({{"password": {name}}}.items()))',
    'value = {{"password": {name}}} if {{"password": {name}}} else {{}}',
    'value = {{"password": {name}}} | {{"port": 1}}',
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
    'value = sorted([*f"<{{{name}}}>"])',
    "value = len(shapes.plain({name}))",
    "value = 1 if shapes.plain({name}) else 2",
    'value = "-".join([*f"<{{{name}}}>"])',
    'value = "-".join([{name}]).upper()',
    'value = ({{"password": {name}}} | {{"port": 1}})["password"].upper()',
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


# A literal key reads nothing from a library parameter, so a dict that holds one under
# "all" is a documented bound of the check there.
LIBRARY_COPY_ROUTES = [
    *(route for route in COPY_ROUTES if '"all"' not in route),
    "{new} = {old} or {{}}",
]

# Each binds `{new}` to what `{old}` holds, the values of a library parameter.
VALUES_ROUTES = [
    "{new} = {old}",
    "{new} = list({old})",
    "{new} = sorted({old})",
    "{new} = reversed(list({old}))",
    "{new} = filter(None, {old})",
    "{new} = {old} or []",
    "def through{i}(given):\n    return list(given)\n{new} = through{i}({old})",
]


@given(st.lists(st.sampled_from(LIBRARY_COPY_ROUTES), min_size=1, max_size=5))
def test_a_copy_of_a_library_parameter_written_into_text_and_changed_is_flagged(copies):
    lines = ["v0 = data"]
    for i, route in enumerate(copies):
        lines += route.format(old=f"v{i}", new=f"v{i + 1}", i=i).splitlines()
    lines.append(f'value = f"{{v{len(copies)}[key]}}".upper()')
    body = "".join(f"    {line}\n" for line in lines)
    source = f"import copy\ndef opaque(data, key):\n{body}    return value\n"
    found = [f.partition(":")[0] for f in refused_uses(ast.parse(source), KEYS)]
    assert found == [f"line {2 + len(lines)}"], source


@given(
    st.sampled_from(["data", "dict(data)", "(data or {})"]),
    st.lists(st.sampled_from(VALUES_ROUTES), max_size=5),
)
def test_a_library_parameter_s_values_written_into_text_and_changed_are_flagged(
    mapping, routes
):
    lines = [f"v0 = {mapping}.values()"]
    for i, route in enumerate(routes):
        lines += route.format(old=f"v{i}", new=f"v{i + 1}", i=i).splitlines()
    lines.append(f'value = [f"{{each}}".upper() for each in v{len(routes)}]')
    body = "".join(f"    {line}\n" for line in lines)
    source = f"def opaque(data):\n{body}    return value\n"
    found = [f.partition(":")[0] for f in refused_uses(ast.parse(source), KEYS)]
    assert found == [f"line {1 + len(lines)}"], source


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

# Each store target a leaf may be, and whether the check cannot follow a store into it.
STORES = [
    ("name{i}", False),
    ("box.text", True),
    ('store()["k"]', True),
    ('held["k"].text', True),
    ("store().text", True),
    ('box.text["k"]', True),
    ('[held]["k"]', True),
]

# Each stores the unpacked `{values}` into `{target}`, after the `{setup}` it names.
STATEMENTS = [
    ("", "{target} = {values}"),
    ("pair = {values}", "{target} = pair"),
    ("", "for {target} in [{values}]:\n        pass"),
    ("pair = [{values}]", "for {target} in pair:\n        pass"),
    ("", "spare = [1 for {target} in [{values}]]"),
]

PRELUDE = [
    "CACHE = {}",
    "def store():",
    "    return CACHE",
    "def manifests(ctx):",
    '    secret = ctx["redis_password"]',
    '    text = f"<{secret}>"',
    "    box = object()",
    "    held = {}",
]


def _leaves(shape) -> int:
    return 1 if shape == "leaf" else sum(_leaves(part) for part in shape[1])


def _unpack(shape, leaf) -> str:
    """The text of `shape` with `leaf(i, nested)` standing at its i-th leaf, in order."""
    counter = iter(range(100))

    def render(part, nested: bool) -> str:
        if part == "leaf":
            return leaf(next(counter), nested)
        opener, parts = part
        closer = ")" if opener == "(" else "]"
        items = [render(p, True) for p in parts]
        # Two starred names in one target do not compile, so only the first keeps its star.
        stars = [i for i, p in enumerate(parts) if p == "leaf" and items[i][0] == "*"]
        for i in stars[1:]:
            items[i] = items[i][1:]
        return f"{opener}{', '.join(items)},{closer}"

    return render(shape, False)


@st.composite
def unpacks(draw):
    """A nested shape, the leaf that holds a secret or text, and each leaf's store and star."""
    shape = draw(unpack_shapes)
    count = _leaves(shape)
    stores = draw(st.lists(st.sampled_from(STORES), min_size=count, max_size=count))
    stars = draw(st.lists(st.booleans(), min_size=count, max_size=count))
    held = draw(st.sampled_from(["secret", "text"]))
    return shape, (draw(st.integers(0, count - 1)), held), stores, stars


def _module(setup: str, statement: str) -> tuple[ast.Module, int]:
    """A builder that runs `statement` after `setup`, and the statement's line."""
    lines = [*PRELUDE, *(f"    {line}" for line in setup.splitlines())]
    first = len(lines) + 1
    lines += (
        f"    {line}" if i == 0 else line
        for i, line in enumerate(statement.splitlines())
    )
    lines.append('    return {"secret.yaml": [1]}')
    source = "\n".join(lines) + "\n"
    compile(source, "<builder>", "exec")
    return ast.parse(source), first


@given(unpacks(), st.sampled_from(STATEMENTS))
def test_a_secret_stored_where_the_check_cannot_follow_it_is_flagged_at_any_depth(
    unpack, statement
):
    shape, (secret_at, held), stores, stars = unpack
    target = _unpack(
        shape, lambda i, nested: "*" * (nested and stars[i]) + stores[i][0].format(i=i)
    )
    values = _unpack(shape, lambda i, _nested: held if i == secret_at else "1")
    setup, text = statement
    tree, line = _module(
        setup.format(values=values), text.format(target=target, values=values)
    )
    found = {f.partition(":")[0] for f in refused_uses(tree, KEYS, ENTRY)}
    unreachable = any(bad for _store, bad in stores)
    assert found == ({f"line {line}"} if unreachable else set())


@given(st.sampled_from(STORES))
def test_a_holder_added_to_a_store_is_flagged_where_the_check_cannot_follow_it(store):
    target, unreachable = store
    tree, line = _module("", f"{target.format(i=0)} += [secret]")
    found = {f.partition(":")[0] for f in refused_uses(tree, KEYS, ENTRY)}
    assert found == ({f"line {line}"} if unreachable else set())


# Each binds `y` in a class body to what `{name}` carries; `keep` is a function of the module.
CLASS_BINDERS = [
    "(y := {name})",
    "def m(self, x=keep([(y := {name})])):\n    return 1",
    "f = lambda x=keep([(y := {name})]): 1",
    "@keep([(y := {name})])\ndef m(self):\n    return 1",
    "match [{name}]:\n    case [y]:\n        pass",
    "match [1, {name}]:\n    case [_, *y]:\n        pass",
    "match [{name}]:\n    case _ as y:\n        pass",
    'match {{"k": {name}}}:\n    case {{"k": y}}:\n        pass',
    'match {{"k": {name}}}:\n    case {{**y}}:\n        pass',
]

# Each opens a block the binder sits in, inside the class body.
CLASS_BLOCKS = ["class C{i}:", "if True:", "for spare{i} in [1]:"]


def _bound_in_a_class(
    lines: list[str], binder: str, name: str, blocks: list[str]
) -> tuple[str, set[int]]:
    """`lines` of `manifests`, then `binder` of `name` in a class body, and the binder's lines."""
    head = ["    def keep(given):", "        return 1", "    class C:"]
    opened = [
        f"{'    ' * (depth + 2)}{block.format(i=depth)}"
        for depth, block in enumerate(blocks)
    ]
    indent = "    " * (len(blocks) + 2)
    bound = binder.format(name=name).splitlines()
    first = len(lines) + len(head) + len(opened) + 1
    source = "\n".join(
        [
            *lines,
            *head,
            *opened,
            *(indent + each for each in bound),
            '    return {"secret.yaml": [value]}',
        ]
    )
    return source, set(range(first, first + len(bound)))


def _refused_lines(source: str) -> set[int]:
    return {
        int(f.partition(":")[0].removeprefix("line "))
        for f in refused_uses(ast.parse(source), KEYS, ENTRY)
    }


@given(
    routes,
    st.sampled_from(CLASS_BINDERS),
    st.lists(st.sampled_from(CLASS_BLOCKS), max_size=2),
)
def test_a_secret_bound_in_a_class_body_is_flagged_on_the_binder(
    routes, binder, blocks
):
    tree, _line = _builder(routes, "value = 1")
    lines = ast.unparse(tree).splitlines()[:-1]
    source, binder_lines = _bound_in_a_class(lines, binder, f"v{len(routes)}", blocks)
    found = _refused_lines(source)
    assert found and found <= binder_lines, source


# Each reads from `ctx` what may be a secret, by a key that is no literal.
CTX_READS = [
    "ctx[k]",
    "ctx.get(k)",
    "ctx",
    "dict(ctx)",
    "{**ctx}",
    "ctx.copy()",
    "[*ctx.values()][0]",
]

# Each binds `y` in a class body to what `{name}` carries, as an assignment or a loop does.
CLASS_STORES = [
    "y = {name}",
    "y: str = {name}",
    'y = ""\ny += {name}',
    "for y in [{name}]:\n    pass",
    "y, spare = {name}, 1",
]


@given(
    st.sampled_from(CTX_READS),
    st.sampled_from(CLASS_BINDERS + CLASS_STORES),
    st.lists(st.sampled_from(CLASS_BLOCKS), max_size=2),
)
def test_a_read_of_ctx_bound_in_a_class_body_is_flagged_on_the_binder(
    read, binder, blocks
):
    lines = [
        "def manifests(ctx):",
        '    k = "redis_" + ctx["suffix"]',
        "    value = 1",
    ]
    source, binder_lines = _bound_in_a_class(lines, binder, read, blocks)
    found = _refused_lines(source)
    assert found and found <= binder_lines, source
