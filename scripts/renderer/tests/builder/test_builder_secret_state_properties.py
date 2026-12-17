"""A fill is refused exactly when the name it fills may be a second name for an object, and
a patch of a module or a change to an object it holds is refused at the line that makes it,
whatever binds the object, however the changing method reaches it, and wherever the
change sits.

The patches reach `copy`, `re`, a yaml representer table and a library constant through
what a module the check lets a builder import binds, so no refusal of the import itself can
stand in for one of the change.

A change to a container the builder built is clean whatever the container holds, and a
local variable that shares a module function's name leaves that function's parameters
unshared.

The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_secret_state_properties.py
"""

import ast
import keyword

from hypothesis import example, given
from hypothesis import strategies as st

from renderer.builders.role import ENTRY
from renderer.builders.secret_unreadable import BY_NAME, FORMATTERS, INTROSPECTION
from renderer.builders.secret_uses import refused_uses

KEYS = {"redis_password"}
FILLED = "a secret fills what the check cannot follow"

# Each fills `{name}`, a dict, with a secret.
FILLS = [
    '{name}["k"] = f"{{pw}}"',
    '{name}.update({{"k": f"{{pw}}"}})',
    '{name}.setdefault("k", f"{{pw}}")',
    '{name} |= {{"k": f"{{pw}}"}}',
    'for {name}["k"] in [f"{{pw}}"]:\n    pass',
]
# Each reaches a module the renderer calls, after the import it names.
REACHES = [
    ("from renderer.builders.role import copy as {alias}\n", "{alias}"),
    ("from renderer.builders import role as {alias}\n", "{alias}.copy"),
    ("from renderer.builders.role import builder_source as {alias}\n", "{alias}.re"),
]
# Each writes `{attr}` of `{module}`.
WRITES = [
    "{module}.{attr} = len",
    'setattr({module}, "{attr}", len)',
    "_m = {module}\n_m.{attr} = len",
]

# Each reaches an object the renderer reads after a builder runs, after the import it names.
OBJECTS = [
    (
        "from renderer.renderer_lib import manifest_yaml as {alias}\n",
        "{alias}._ManifestDumper.yaml_representers",
    ),
    (
        "from renderer.renderer_lib.digest_job import JOB_RESOURCES as {alias}\n",
        "{alias}",
    ),
    (
        "from renderer.builders.role import copy as {alias}\n",
        "{alias}._deepcopy_dispatch",
    ),
]
# Each carries `{obj}` to the change it makes to `{target}`, which the change's last line holds.
BINDERS = [
    ("{change}", "{obj}"),
    ("_m = {obj}\n{change}", "_m"),
    ("def _f(_m):\n    {change}\n_f({obj})", "_m"),
    ("def _g():\n    return {obj}\n_m = _g()\n{change}", "_m"),
    ('_m = getattr({obj}, "copy")()\n{change}', "_m"),
    ("if (_m := {obj}):\n    {change}", "_m"),
    ("for _m in [{obj}]:\n    {change}", "_m"),
    ("_m, _n = {obj}, 1\n{change}", "_m"),
    ('_box = {{"t": {obj}}}\n{change}', '_box["t"]'),
    ('_box = {{}}\n_box["t"] = {obj}\n{change}', '_box["t"]'),
]
# Each changes `{target}` in place, by a call on it or through a method that changes it.
CHANGES = [
    "{target}[str] = len",
    "del {target}[str]",
    "{target}.update({{str: len}})",
    "{target}.setdefault(str, len)",
    "{target}.add_representer(str, len)",
    "{target}.pop(str)",
    "dict.update({target}, {{str: len}})",
    "_u = dict.update; _u({target}, {{str: len}})",
    "_u = {target}.update; _u({{str: len}})",
    "list(map(dict.update, [{target}], [{{str: len}}]))",
    'getattr({target}, "update")({{str: len}})',
]

_identifiers = st.from_regex(r"[a-z][a-z0-9_]{0,6}", fullmatch=True).filter(
    lambda name: not keyword.iskeyword(name) and name not in {"re", "copy"}
)


def _indented(text: str) -> str:
    return "".join(f"    {line}\n" for line in text.splitlines())


@given(
    chain=st.integers(1, 4),
    data=st.data(),
    fill=st.sampled_from(FILLS),
)
def test_a_fill_is_refused_exactly_when_its_name_is_not_the_one_a_display_bound(
    chain, data, fill
):
    filled = data.draw(st.integers(0, chain - 1))
    names = [f"a{i}" for i in range(chain)]
    body = "a0 = {}\n" + "".join(f"a{i} = a{i - 1}\n" for i in range(1, chain))
    body += fill.format(name=names[filled]) + "\n"
    source = (
        'def manifests(ctx):\n    pw = ctx["redis_password"]\n'
        + _indented(body)
        + f'    return {{"secret.yaml": [{", ".join(names)}]}}\n'
    )

    found = [f for f in refused_uses(ast.parse(source), KEYS, ENTRY) if FILLED in f]

    assert found == (
        [f"line {chain + 3}: {FILLED}; fill a name bound to a new display"]
        if filled
        else []
    )


@given(
    reach=st.sampled_from(REACHES),
    write=st.sampled_from(WRITES),
    site=st.sampled_from(["top", "entry", "helper"]),
    alias=_identifiers,
    attr=_identifiers,
)
@example(reach=REACHES[0], write=WRITES[2], site="entry", alias="m", attr="k")
def test_a_patch_of_a_module_is_refused_wherever_it_sits(
    reach, write, site, alias, attr
):
    imports, module = (part.format(alias=alias) for part in reach)
    patch = write.format(module=module, attr=attr)
    entry = 'def manifests(ctx):\n    return {"secret.yaml": [1]}\n'
    if site == "top":
        source = imports + patch + "\n" + entry
    elif site == "entry":
        source = (
            imports
            + "def manifests(ctx):\n"
            + _indented(patch)
            + '    return {"secret.yaml": [1]}\n'
        )
    else:
        source = imports + "def patch():\n" + _indented(patch) + entry
    last = patch.splitlines()[-1]
    line = next(
        i for i, text in enumerate(source.splitlines(), 1) if text.strip() == last
    )

    found = refused_uses(ast.parse(source), KEYS, ENTRY)

    assert not [f for f in found if f.startswith("line 1:")], found
    assert [f for f in found if f.startswith(f"line {line}: a builder ")], found


@given(
    reach=st.sampled_from(OBJECTS),
    binder=st.sampled_from(BINDERS),
    change=st.sampled_from(CHANGES),
    site=st.sampled_from(["top", "entry", "helper"]),
    alias=_identifiers,
)
@example(
    reach=OBJECTS[1], binder=BINDERS[7], change=CHANGES[0], site="entry", alias="n"
)
@example(
    reach=OBJECTS[1], binder=BINDERS[2], change=CHANGES[0], site="entry", alias="f"
)
@example(
    reach=OBJECTS[1], binder=BINDERS[8], change=CHANGES[0], site="entry", alias="box"
)
@example(
    reach=OBJECTS[1], binder=BINDERS[0], change=CHANGES[8], site="entry", alias="u"
)
def test_a_change_to_a_shared_object_is_refused_whatever_binds_it(
    reach, binder, change, site, alias
):
    imports, obj = (part.format(alias=alias) for part in reach)
    text, target = binder
    changed = change.format(target=target.format(obj=obj))
    block = text.format(obj=obj, change=changed)
    entry = 'def manifests(ctx):\n    return {"secret.yaml": [1]}\n'
    if site == "top":
        source = imports + block + "\n" + entry
    elif site == "entry":
        source = (
            imports
            + "def manifests(ctx):\n"
            + _indented(block)
            + '    return {"secret.yaml": [1]}\n'
        )
    else:
        source = imports + "def patch():\n" + _indented(block) + entry
    line = next(
        i for i, text in enumerate(source.splitlines(), 1) if text.strip() == changed
    )

    found = refused_uses(ast.parse(source), KEYS, ENTRY)

    assert not [f for f in found if f.startswith("line 1:")], found
    assert [f for f in found if f.startswith(f"line {line}: a builder ")], source


# Each builds `box`, a container of the builder's own that holds `{obj}`.
HOLDERS = [
    "box = [{obj}]",
    'box = {{"t": {obj}}}',
    "box = []\nbox.append({obj})",
    "box: list = [{obj}]",
]
# Each changes `box` itself, never an object it holds.
OWN_CHANGES = [
    'box["k"] = {obj}',
    "del box[0]",
    "box.append({obj})",
    'box.update({{"k": {obj}}})',
    "box += [{obj}]",
    "box.pop()",
]
CHANGED = ("a builder changes no object", "a builder calls a method that changes")
_names = _identifiers.filter(
    lambda name: (
        name not in {"rule", "other", "manifests", "ctx", "out", "xs", "n"}
        and name not in FORMATTERS | INTROSPECTION | BY_NAME.keys()
    )
)


@given(
    reach=st.sampled_from(OBJECTS),
    holder=st.sampled_from(HOLDERS),
    change=st.sampled_from(OWN_CHANGES),
    alias=_identifiers,
)
def test_a_change_to_a_container_the_builder_built_is_clean_whatever_it_holds(
    reach, holder, change, alias
):
    imports, obj = (part.format(alias=alias) for part in reach)
    block = holder.format(obj=obj) + "\n" + change.format(obj=obj)
    source = (
        imports
        + "def manifests(ctx):\n"
        + _indented(block)
        + '    return {"secret.yaml": [box]}\n'
    )

    found = refused_uses(ast.parse(source), KEYS, ENTRY)

    assert not [f for f in found if any(c in f for c in CHANGED)], source


@given(name=_names)
def test_a_local_named_as_a_module_function_leaves_its_parameters_unshared(name):
    source = (
        f"def {name}(n):\n    return {{'n': n}}\n"
        "def rule(xs):\n    out = {}\n    out['x'] = list(xs)\n    return out\n"
        f"def other():\n    {name} = 1\n    return {name}\n"
        f"def manifests(ctx):\n    return {{'a.yaml': [rule([{name}(1)])]}}\n"
    )

    assert refused_uses(ast.parse(source), KEYS, ENTRY) == []


# Each binds `{alias}`, the name of an imported library module, to a holder of `{obj}`.
SHADOWS = [
    "def _set({alias}):\n    t = {alias}.{method}('t')\n    t[str] = len\n_set({{'t': {obj}}})",
    "def _set():\n    {alias} = {{'t': {obj}}}\n    t = {alias}.{method}('t')\n    t[str] = len",
    "for {alias} in [{{'t': {obj}}}]:\n    t = {alias}.{method}('t')\n    t[str] = len",
]
_methods = _identifiers.filter(lambda name: not name.startswith("_"))


@given(
    shadow=st.sampled_from(SHADOWS),
    library=st.sampled_from(["renderer.builders", "renderer.renderer_lib"]),
    alias=_identifiers,
    method=_methods,
)
def test_a_call_through_a_name_that_shadows_a_library_import_is_not_trusted(
    shadow, library, alias, method
):
    imports = (
        "from renderer.renderer_lib.digest_job import JOB_RESOURCES\n"
        f"from {library} import digest8 as {alias}\n"
    )
    block = shadow.format(alias=alias, method=method, obj="JOB_RESOURCES")
    source = imports + block + '\ndef manifests(ctx):\n    return {"a.yaml": [1]}\n'
    line = next(
        i
        for i, text in enumerate(source.splitlines(), 1)
        if text.strip() == "t[str] = len"
    )

    found = refused_uses(ast.parse(source), KEYS, ENTRY)

    assert f"line {line}: a builder changes no object it did not build" in found, source
