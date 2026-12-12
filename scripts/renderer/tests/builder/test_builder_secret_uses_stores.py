"""`refused_uses` refuses a secret stored where the check cannot follow it to a reader.

That is an attribute, and an item under a chain that no name roots, as `store()["k"]` is. Each
form of a store is covered: a plain assignment, an unpacking, a `for` or comprehension target
and an augmented assignment. In a class body a walrus and a `match` capture are stores too,
and so is a walrus in a default or a decorator of a function defined there. A class body's
store is refused whatever its value carries, a read of `ctx` by a computed key or a library
parameter as much as a secret, because the check reads no class attribute. An item of a
name that an unpack, a `for` or a comprehension binds is refused as an index, as it is on
master.
A text that is no holder, unpacked or stored into a slice, is refused too, because either
iterates it.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_secret_uses_stores.py
"""

import ast

import pytest

from renderer.builders.role import ENTRY
from renderer.builders.secret_uses import refused_uses

KEYS = {"redis_password"}
STORED = "stored on an attribute or in a class body"
UNROOTED = f"{STORED}, or under a target no name roots"
# A function that hands back a dict the module holds, so a store under its call has no name.
INDEXED = "a secret is indexed or sliced"
SPLIT = "a secret is unpacked or stored into a slice"
TEXT = 'text = f"<{password}>"\n    '
COMPUTED = 'k = "redis_" + ctx["suffix"]\n    '
STORE = "value = object()\n    CACHE = {}\n    def store():\n        return CACHE\n    "

# Each is the body of `manifests(ctx)`, and `password` is the secret.
REFUSED = {
    "a tuple unpacked onto an attribute": (
        "value = object()\n    value.text, spare = password, 1",
        STORED,
    ),
    "a list unpacked onto an attribute": (
        "value = object()\n    [spare, value.text] = [1, password]",
        STORED,
    ),
    "a starred attribute": (
        "value = object()\n    spare, *value.text = 1, password",
        STORED,
    ),
    "a holder unpacked onto an attribute": (
        "value = object()\n    pair = [password, 1]\n    value.text, spare = pair",
        STORED,
    ),
    "a for target that is an attribute": (
        "value = object()\n    for value.text in [password]:\n        pass",
        STORED,
    ),
    "a comprehension target that is an attribute": (
        "value = object()\n    held = [1 for value.text in [password]]",
        STORED,
    ),
    "an augmented assignment onto an attribute": (
        "value = object()\n    value.text += [password]",
        STORED,
    ),
    "a call-rooted item in a tuple unpack": (
        STORE + 'pair = [password, 1]\n    store()["k"], spare = pair',
        UNROOTED,
    ),
    "a call-rooted item unpacked from a star": (
        STORE + 'pair = [password, 1]\n    store()["k"], spare = *pair,',
        UNROOTED,
    ),
    "a call-rooted for target": (
        STORE + 'for store()["k"] in [password]:\n        pass',
        UNROOTED,
    ),
    "a call-rooted comprehension target": (
        STORE + 'held = [1 for store()["k"] in [password]]',
        UNROOTED,
    ),
    "a call-rooted for target that unpacks": (
        STORE
        + 'pair = [password, 1]\n    for store()["k"], spare in [pair]:\n        pass',
        UNROOTED,
    ),
    "an item of a list display in an unpack": (
        STORE + 'pair = [password, 1]\n    [CACHE][0]["k"], spare = pair',
        UNROOTED,
    ),
    "an attribute's item of a call in an unpack": (
        STORE + "pair = [password, 1]\n    shapes.get().text[0], spare = pair",
        UNROOTED,
    ),
    "a call-rooted item": (STORE + 'store()["k"] = password', UNROOTED),
    "a call-rooted item in a tuple store": (
        STORE + 'store()["k"], spare = password, 1',
        UNROOTED,
    ),
    "an item of a list display": (STORE + '[CACHE][0]["k"] = password', UNROOTED),
    "a call-rooted item augmented": (
        STORE + 'store()["k"] += [password]',
        UNROOTED,
    ),
    "an attribute's item of a call augmented": (
        STORE + "shapes.get().text[0] += [password]",
        UNROOTED,
    ),
    "an attribute's item of a call": (
        STORE + "shapes.get().text[0] = password",
        UNROOTED,
    ),
    "a for target that is an item of a class body's name": (
        'pair = [password, 1]\n    class C:\n        d = {}\n        for d["k"] in pair:\n'
        '            pass\n    value = C.d["k"].upper()',
        STORED,
    ),
    "a for target that is an index of a class body's name": (
        "pair = [password, 1]\n    class C:\n        d = [0]\n        for d[0] in pair:\n"
        "            pass\n    value = C.d[0][1:]",
        STORED,
    ),
    "a for target that is a name in a class body": (
        "class C:\n        for text in [password]:\n            pass\n    value = C.text.upper()",
        STORED,
    ),
    "an augmented assignment onto an item of a class body's name": (
        'class C:\n        d = {}\n        d["k"] += [password]\n    value = C.d["k"][0]',
        STORED,
    ),
    "a comprehension target that is an item in a class body": (
        'pair = [password, 1]\n    class C:\n        d = {}\n        held = [1 for d["k"] in pair]\n'
        "    value = C.held",
        STORED,
    ),
    "a walrus in a class body": (
        TEXT + "class C:\n        (y := text)\n    value = C.y.upper()",
        STORED,
    ),
    "a walrus in a nested class body": (
        TEXT
        + "class O:\n        class C:\n            (y := text)\n    value = O.C.y.upper()",
        STORED,
    ),
    "a walrus in a method's default": (
        TEXT + "def keep(v):\n        return 1\n    class C:\n"
        "        def m(self, x=keep([(y := text)])):\n            return 1\n"
        "    value = C.y.upper()",
        STORED,
    ),
    "a walrus in a lambda's default": (
        TEXT + "def keep(v):\n        return 1\n    class C:\n"
        "        f = lambda x=keep([(y := text)]): 1\n    value = C.y.upper()",
        STORED,
    ),
    "a walrus in a decorator": (
        TEXT + "def keep(v):\n        return 1\n    class C:\n"
        "        @keep([(y := text)])\n        def m(self):\n            return 1\n"
        "    value = C.y.upper()",
        STORED,
    ),
    "a match sequence capture in a class body": (
        TEXT
        + "class C:\n        match [text]:\n            case [y]:\n                pass\n"
        "    value = C.y.upper()",
        STORED,
    ),
    "a match star capture in a class body": (
        TEXT
        + "class C:\n        match [text]:\n            case [*y]:\n                pass\n"
        "    value = C.y[0].upper()",
        STORED,
    ),
    "a match capture by as in a class body": (
        TEXT
        + "class C:\n        match [text]:\n            case _ as y:\n                pass\n"
        "    value = C.y[0].upper()",
        STORED,
    ),
    "a bare match capture in a class body": (
        TEXT
        + "class C:\n        match [text]:\n            case y:\n                pass\n"
        "    value = C.y[0].upper()",
        STORED,
    ),
    "a match mapping capture in a class body": (
        TEXT + 'class C:\n        match {"k": text}:\n            case {"k": y}:\n'
        "                pass\n    value = C.y.upper()",
        STORED,
    ),
    "a match mapping capture of a secret key in a class body": (
        'class C:\n        match ctx:\n            case {"redis_password": y}:\n'
        "                pass\n    value = C.y",
        STORED,
    ),
    "a match mapping rest in a class body": (
        TEXT + 'class C:\n        match {"k": text}:\n            case {**y}:\n'
        '                pass\n    value = C.y["k"].upper()',
        STORED,
    ),
    "a read by a computed key in a class body": (
        COMPUTED + 'class C:\n        y = ctx[k]\n    value = f"{C.y}".upper()',
        STORED,
    ),
    "a read by a computed key unpacked in a class body": (
        COMPUTED + 'class C:\n        y, z = ctx[k], 1\n    value = f"{C.y}".upper()',
        STORED,
    ),
    "a for over ctx.values() in a class body": (
        "class C:\n        for y in ctx.values():\n            pass\n"
        '    value = f"{C.y}".upper()',
        STORED,
    ),
    "a walrus of a read by a computed key in a class body": (
        COMPUTED + 'class C:\n        (y := ctx[k])\n    value = f"{C.y}".upper()',
        STORED,
    ),
    "a match capture of a read by a computed key in a class body": (
        COMPUTED + "class C:\n        match ctx[k]:\n            case y:\n"
        '                pass\n    value = f"{C.y}".upper()',
        STORED,
    ),
    "a walrus of a read by a computed key in a method's default": (
        COMPUTED + "def keep(v):\n        return 1\n    class C:\n"
        "        def m(self, x=keep([(y := ctx[k])])):\n            return 1\n"
        '    value = f"{C.y}".upper()',
        STORED,
    ),
    "a text unpacked into a starred item": (
        TEXT + 'd = {}\n    d["k"], *spare = text\n    value = d',
        SPLIT,
    ),
    "a holder of text unpacked into a slice": (
        TEXT
        + "lst = [0]\n    pair = [text, 1]\n    lst[0:1], spare = pair\n    value = lst",
        SPLIT,
    ),
    "a for target that is a slice": (
        TEXT + "lst = [0]\n    for lst[0:1] in [text]:\n        pass\n    value = lst",
        SPLIT,
    ),
    "a comprehension target that is a slice": (
        TEXT + "lst = [0]\n    held = [1 for lst[0:1] in [text]]\n    value = lst",
        SPLIT,
    ),
    "a text unpacked into an item": (
        TEXT + 'd = {}\n    d["k"], spare = text\n    value = d',
        SPLIT,
    ),
    "a text unpacked into a starred name": (
        TEXT + "a, *b = text\n    value = a",
        SPLIT,
    ),
    "a text stored into a slice": (
        TEXT + "lst = [0]\n    lst[0:1] = text\n    value = lst",
        SPLIT,
    ),
    "an item of a name, unpacked": (
        'd = {}\n    pair = [password, 1]\n    d["k"], spare = pair\n    value = d',
        INDEXED,
    ),
    "an item of a name, as a for target": (
        'd = {}\n    pair = [password, 1]\n    for d["k"] in pair:\n        pass\n    value = d',
        INDEXED,
    ),
    "an item of a name read back after an unpack": (
        'd = {}\n    pair = [password, 1]\n    d["k"], spare = pair\n'
        '    value = d["k"].upper()',
        "a secret's .upper is read",
    ),
}

ACCEPTED = {
    "a tuple unpacked into names": "value, spare = password, 1",
    "a tuple unpacked onto an attribute that holds no secret": (
        'value = object()\n    value.text, spare = "a", 1'
    ),
    "a for target that is a name": "for value in [password]:\n        pass",
    "a for target that is an attribute over no secret": (
        "value = object()\n    for value.text in [1, 2]:\n        pass"
    ),
    "a display stored into a slice": "lst = [0]\n    lst[0:1] = [password]\n    value = lst",
    "a holder unpacked into names": "a, *b = [password, 1]\n    value = a",
    "a walrus in a function body": "z = [(value := password)]",
    "a walrus in a method body": (
        "class C:\n        def m(self):\n            z = [(y := password)]\n"
        "            return 1\n    value = password"
    ),
    "a match capture in a function body": (
        "match [password]:\n        case [value]:\n            pass"
    ),
    "a match capture of no secret in a class body": (
        'class C:\n        match ctx:\n            case {"port": y}:\n'
        "                pass\n    value = password"
    ),
    "a read by a literal key that names no secret, in a class body": (
        'class C:\n        y = ctx["port"]\n    value = password'
    ),
    "an item of a name, stored": (
        'd = {}\n    d["k"], spare = password, 1\n    value = d'
    ),
}


def _builder(body: str) -> ast.Module:
    return ast.parse(
        "from renderer.builders import shapes\n"
        "def manifests(ctx):\n"
        '    password = ctx["redis_password"]\n'
        f"    {body}\n"
        '    return {"secret.yaml": [value]}\n'
    )


@pytest.mark.parametrize("body, problem", REFUSED.values(), ids=REFUSED.keys())
def test_a_secret_stored_out_of_reach_is_flagged(body, problem):
    found = refused_uses(_builder(body), KEYS, ENTRY)
    assert any(problem in each for each in found)


@pytest.mark.parametrize("body", ACCEPTED.values(), ids=ACCEPTED.keys())
def test_a_secret_stored_where_the_check_follows_it_is_clean(body):
    assert not refused_uses(_builder(body), KEYS, ENTRY)


LIBRARY_CLASS_STORES = {
    "an assignment": "k = secret",
    "an unpacking": "k, spare = secret, 1",
}


@pytest.mark.parametrize(
    "store", LIBRARY_CLASS_STORES.values(), ids=LIBRARY_CLASS_STORES.keys()
)
def test_a_library_parameter_stored_in_a_class_body_is_flagged(store):
    source = f'def f(secret):\n    class D:\n        {store}\n    return f"{{D.k}}".upper()\n'
    assert any(STORED in each for each in refused_uses(ast.parse(source), KEYS))
