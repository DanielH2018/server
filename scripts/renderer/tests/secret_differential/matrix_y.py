"""Matrix y: stores out of the check's reach, under unrooted chains, attributes and class bodies."""

import textwrap

HEAD = """from renderer.builders.shapes import plain
from renderer.builders import shapes
CACHE = {}
def store():
    return CACHE
def manifests(ctx):
    password = ctx["redis_password"]
    text = f"<{password}>"
    pair = [password, 1]
    d = {}
    box = d
    def local():
        return pair
"""

VALUES = {
    "pw": "password",
    "pair": "pair",
    "text": "text",
    "star_text": "[*text]",
    "plain": "plain(password)",
    "walrus": "(w := pair)",
    "comp": "[x for x in pair]",
    "local": "local()",
    "ifexp": '(pair if ctx["a"] else 1)',
    "boolop": "(pair or [])",
    "dictsplat": '{**{"a": password}}',
    "starpair": "[*pair]",
    "dict": '{"a": password}',
}

TARGETS = {
    "call_item": 'store()["k"]',
    "attr": "box.text",
    "attr_item": 'box.text["k"]',
    "item_attr": 'd["k"].text',
    "list_item": '[d][0]["k"]',
    "ifexp_item": '(d if ctx["a"] else d)["k"]',
    "walrus_item": '(dd := d)["k"]',
    "boolop_item": '(d or CACHE)["k"]',
    "call_slice": "store()[0:1]",
    "starred_call": None,
}

STATEMENTS = {
    "assign": "{t} = {v}",
    "tuple": "{t}, spare = {v}, 1",
    "tuple_from": "{t}, *spare = {v}",
    "for": "for {t} in [{v}]:\n    pass",
    "for_direct": "for {t} in {v}:\n    pass",
    "comp": "held = [1 for {t} in [{v}]]",
    "aug": "{t} += [{v}]",
    "ann": "{t}: object = {v}",
    "with": "with {v} as {t}:\n    pass",
    "with_tuple": "with {v} as ({t}, spare):\n    pass",
    "async_for": "async def af():\n    async for {t} in [{v}]:\n        pass\naf()",
    "async_comp": "async def af():\n    return [1 async for {t} in [{v}]]\naf()",
    "async_with": "async def af():\n    async with {v} as {t}:\n        pass\naf()",
}


def ind(s, n=1):
    return textwrap.indent(s, "    " * n)


CASES = {}
for sn, st in STATEMENTS.items():
    for tn, t in TARGETS.items():
        if t is None:
            continue
        for vn, v in VALUES.items():
            s = st.format(t=t, v=v)
            CASES[f"fn|{sn}|{tn}|{vn}"] = (
                HEAD + ind(s) + '\n    return {"secret.yaml": [1]}\n'
            )

# Class-body binders.
CLS = {
    "assign": "y = {v}",
    "tuple": "y, spare = {v}, 1",
    "for": "for y in [{v}]:\n    pass",
    "aug": "y = []\ny += [{v}]",
    "ann": "y: object = {v}",
    "with": "with {v} as y:\n    pass",
    "match_capture": "match [{v}]:\n    case [y]:\n        pass",
    "match_star": "match [{v}, 1]:\n    case [*y]:\n        pass",
    "match_mapping": 'match {{"a": {v}}}:\n    case {{"a": y}}:\n        pass',
    "match_as": "match {v}:\n    case _ as y:\n        pass",
    "import_as": "import os as y\ny = {v}",
    "try_except_as": "try:\n    pass\nexcept Exception as y:\n    pass\nz = {v}",
    "nested_def_default": "def m(self, y={v}):\n    pass",
    "lambda_default": "f = lambda y={v}: y",
    "del_then": "y = {v}\ndel y",
}
for sn, st in CLS.items():
    for vn, v in VALUES.items():
        s = "class C:\n" + ind(st.format(v=v))
        CASES[f"cls|{sn}|-|{vn}"] = (
            HEAD + ind(s) + '\n    value = C.y\n    return {"secret.yaml": [1]}\n'
        )
