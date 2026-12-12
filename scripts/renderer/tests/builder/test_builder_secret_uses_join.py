"""The case table for a str literal's join: what `refused_uses` decides about holders.

`refused_uses` passes `"sep".join([a, b])`, a str literal over a list or tuple display
with no star, because it writes each element whole and no builder can rebind a method of a
str literal. Every other call, test, `|`, format and read that hands a holder's items on
stays refused, because a builder can rebind `list`, `sorted`, `copy.deepcopy` and the rest
by an alias, `setattr`, `sys.modules` or `__import__`, or reach a class's `__ror__` or
`__deepcopy__`. Each refused row sits beside the passed row it could be mistaken for. The
table is the specification of the rule; a change to the check keeps every row green.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_secret_uses_join.py
"""

import ast

import pytest

from renderer.builders.role import ENTRY
from renderer.builders.secret_uses import refused_uses

KEYS = {"redis_password"}

# `held` is a dict that holds a secret under a literal key.
HELD = 'pw = ctx["redis_password"]\n    held = {"name": ctx["domain"], "pw": pw}\n    '

# Each writes its elements whole into a secret, which then ships unchanged.
JOIN_PASSED = {
    "a join of a list display": 'value = "\\n".join([f"requirepass {pw}", "port 6379"])',
    "a join of a tuple display": 'value = "-".join((f"{pw}", "port"))',
}

# Each sits beside a row of `JOIN_PASSED` and could change a secret, or reaches one by a
# route the literal-key read cannot see.
# Pairs whose keys are the characters of a secret.
CHARACTER_PAIRS = '[(c, 1) for c in [*f"{pw}"]]'

JOIN_REFUSED = {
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
    **{
        f"a dict's shared item {route}": (
            f'lst = []\n    shared = {{"name": lst, "pw": pw}}\n    {fill}\n'
            '    value = shared["name"][0].upper()',
            "a secret's .upper is read",
        )
        for route, fill in {
            "a method fills": 'shared["name"].append(f"{pw}")',
            "filled through a name": 'item = shared["name"]\n    item.append(f"{pw}")',
            "filled in a loop over its values": (
                'for v in shared.values():\n        v.append(f"{pw}")'
            ),
            "filled through a shallow copy": (
                'clone = dict(shared)\n    clone["name"].append(f"{pw}")'
            ),
            "a helper fills": (
                'def fill(h):\n        h.append(f"{pw}")\n    fill(shared["name"])'
            ),
        }.items()
    },
    **{
        f"{use} of a dict {route}": (
            f"{fill}\n    value = {ending}",
            "passed to a call" if "(" in ending else "sits in a IfExp",
        )
        for route, fill in {
            ".update() fills with a secret's characters": (
                f"keyed = {{}}\n    keyed.update({CHARACTER_PAIRS})"
            ),
            ".update() fills with a dict of a secret's characters": (
                f"keyed = {{}}\n    keyed.update(dict({CHARACTER_PAIRS}))"
            ),
            ".setdefault() fills with a secret's characters": (
                'keyed = {}\n    for c in [*f"{pw}"]:\n        keyed.setdefault(c, 1)'
            ),
            "a ** spread of a secret's characters builds": (
                f"keyed = {{**dict({CHARACTER_PAIRS})}}"
            ),
        }.items()
        for use, ending in {
            "sorted": "sorted(keyed)",
            "sorted items": "dict(sorted(keyed.items()))",
            "len": "len(keyed)",
            "a test": "1 if keyed else 2",
        }.items()
    },
    "sorted in a closure of a dict filled after": (
        "keyed = {}\n    def keys():\n        return sorted(keyed)\n"
        f"    keyed.update({CHARACTER_PAIRS})\n    value = keys()",
        "passed to a call",
    ),
    "a method on a dict's item, then its values iterated": (
        'name = held["name"].lower()\n    value = [f"{v}" for k, v in held.items()]',
        "a secret's .lower is read",
    ),
    "a dict's shared item filled through a list it was shipped into": (
        'lst = []\n    shared = {"name": lst, "pw": pw}\n    box = [shared]\n'
        '    box[0]["name"].append(f"{pw}")\n    value = shared["name"][0].upper()',
        "a secret's .upper is read",
    ),
    "a method on a dict's item, then the dict stored into through an alias": (
        'name = held["name"].lower()\n    alias = held\n    alias["name"] = pw\n'
        "    value = [name, held]",
        "a secret's .lower is read",
    ),
    "an operand of | that is text": ('value = held | f"{pw}"', "an operand of BitOr"),
    "a method on an item of a merged holder": (
        'value = (held | {"x": 1})["pw"].upper()',
        "a secret's .upper is read",
    ),
    "a format of a secret a literal key reads": (
        'value = "{}".format(ctx["redis_password"])',
        ".format() interpolates",
    ),
    "a method on a format of literal-key reads": (
        'value = "{}".format(ctx["domain"]).upper()',
        ".format() interpolates",
    ),
    "a format of literal-key reads in an error": (
        "with contextlib.nullcontext(ctx) as c:\n"
        '        raise ValueError("{}".format(c["domain"]))',
        ".format() interpolates",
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


def _builder(body: str, imports: str = "import contextlib, copy\n") -> str:
    return (
        f"{imports}"
        "def manifests(ctx):\n"
        '    key = "redis_" + ctx["suffix"]\n'
        f"    {HELD}{body}\n"
        '    return {"secret.yaml": [value]}\n'
    )


@pytest.mark.parametrize("body", JOIN_PASSED.values(), ids=JOIN_PASSED.keys())
def test_a_join_of_a_display_by_a_str_literal_is_clean(body):
    assert refused_uses(ast.parse(_builder(body, imports="")), KEYS, ENTRY) == []


@pytest.mark.parametrize(
    "body, problem", JOIN_REFUSED.values(), ids=JOIN_REFUSED.keys()
)
def test_a_route_that_could_change_a_secret_is_flagged(body, problem):
    found = refused_uses(ast.parse(_builder(body)), KEYS, ENTRY)
    assert any(problem in line for line in found), found
