"""A fill is refused exactly when the name it fills may be a second name for an object, and
a patch of a module is refused at the line that writes it, wherever it sits.

The patches reach `copy` and `sys` through what a renderer module the check lets a builder
import binds, so no refusal of the import itself can stand in for one of the write.

The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_secret_state_properties.py
"""

import ast
import keyword

from hypothesis import given
from hypothesis import strategies as st

from renderer.builders.role import ENTRY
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
    (
        "from renderer.builders.role import builder_source as {alias}\n",
        '{alias}.sys.modules["copy"]',
    ),
    ("from renderer.builders.role import builder_source as {alias}\n", "{alias}.sys"),
]
# Each writes `{attr}` of `{module}`.
WRITES = [
    "{module}.{attr} = len",
    'setattr({module}, "{attr}", len)',
    "m = {module}\nm.{attr} = len",
]

_identifiers = st.from_regex(r"[a-z][a-z0-9_]{0,6}", fullmatch=True).filter(
    lambda name: not keyword.iskeyword(name) and name not in {"m", "sys", "copy"}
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
