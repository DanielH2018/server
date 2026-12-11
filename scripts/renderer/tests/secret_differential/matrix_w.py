"""Matrix w: walrus and match-capture binders x sources x where the binder sits."""

import textwrap

HEAD = """from renderer.builders.shapes import plain, unwrap
from renderer.builders import shapes
def manifests(ctx):
    password = ctx["redis_password"]
    text = f"<{password}>"
    pair = [password, 1]
    chars = [*text]
"""

SOURCES = {
    "text": "text",
    "password": "password",
    "pair": "pair",
    "chars": "chars",
    "star_text": "[*text]",
    "plain_pw": "plain(password)",
    "list_text": "[text]",
    "ctx": "ctx",
    "port": 'ctx["port"]',
    "copy": "dict(ctx)",
    "const": '"x"',
}

# Each binds `y` from {v}, in a block that {ctx} places.
BINDERS = {
    "walrus_stmt": "(y := {v})",
    "walrus_in_assign": "z = [(y := {v})]",
    "walrus_in_call": "print((y := {v}))",
    "walrus_in_if": "if (y := {v}):\n    pass",
    "walrus_in_default": "def m(self, x=(y := {v})):\n    return 1",
    "walrus_in_kwdefault": "def m(self, *, x=(y := {v})):\n    return 1",
    "walrus_in_lambda_default": "f = lambda x=(y := {v}): 1",
    "walrus_in_decorator": "@(y := {v}).__class__\ndef m(self):\n    return 1",
    "walrus_default_list": "def m(self, x=[(y := {v})]):\n    return 1",
    "walrus_kwdefault_list": "def m(self, *, x=[(y := {v})]):\n    return 1",
    "walrus_lambda_default_list": "f = lambda x=[(y := {v})]: 1",
    "walrus_annotation_list": "def m(self) -> [(y := {v})]:\n    return 1",
    "walrus_arg_annotation_list": "def m(self, x: [(y := {v})]):\n    return 1",
    "walrus_default_call": "def keep(v):\n    return 1\ndef m(self, x=keep([(y := {v})])):\n    return 1",
    "walrus_lambda_default_call": "def keep(v):\n    return 1\nf = lambda x=keep([(y := {v})]): 1",
    "walrus_decorator_call": "def keep(v):\n    return 1\n@keep([(y := {v})])\ndef m(self):\n    return 1",
    "walrus_annotation_call": "def keep(v):\n    return 1\ndef m(self) -> keep([(y := {v})]):\n    return 1",
    "walrus_method_call": "def keep(v):\n    return 1\ndef m(self):\n    z = keep([(y := {v})])\n    return 1",
    "walrus_in_lambda_body": "f = lambda: [(y := {v})]",
    "walrus_in_method_body": "def m(self):\n    z = [(y := {v})]\n    return 1",
    "walrus_in_comp_iter": "z = [1 for c in (y := {v})]",
    "match_seq": "match {v}:\n    case [y]:\n        pass",
    "match_seq_two": "match {v}:\n    case [y, *_]:\n        pass",
    "match_star": "match {v}:\n    case [*y]:\n        pass",
    "match_as": "match {v}:\n    case _ as y:\n        pass",
    "match_bare": "match {v}:\n    case y:\n        pass",
    "match_or": "match {v}:\n    case [y] | (y):\n        pass",
    "match_map_key": 'match {v}:\n    case {{"redis_password": y}}:\n        pass',
    "match_map_any": 'match {v}:\n    case {{"k": y}}:\n        pass',
    "match_map_rest": "match {v}:\n    case {{**y}}:\n        pass",
    "match_class": "match {v}:\n    case str(y):\n        pass",
    "match_nested": "match [{v}]:\n    case [[y]]:\n        pass",
    "assign": "y = {v}",
}

READ = "y.upper()"

# Where the binder sits, and how the shipped value reads `y` back.
CONTEXTS = {
    "class": ("class C:\n{b}\n    pass\nvalue = C.{r}", 1),
    "class_in_class": ("class O:\n    class C:\n{b}\n        pass\nvalue = O.C.{r}", 2),
    "class_in_if": ("class C:\n    if True:\n{b}\n    pass\nvalue = C.{r}", 2),
    "method_body": (
        "class C:\n    def g(self):\n{b}\n        return 1\nvalue = C().g()",
        2,
    ),
    "function": ("{b}\nvalue = {r}", 0),
    "nested_fn": ("def h():\n{b}\n    return {r}\nvalue = h()", 1),
}

CASES = {}
for s, v in SOURCES.items():
    for bn, binder in BINDERS.items():
        for cn, (frame, depth) in CONTEXTS.items():
            block = textwrap.indent(binder.format(v=v), "    " * depth)
            body = frame.format(b=block, r=READ)
            src = (
                HEAD
                + textwrap.indent(body, "    ")
                + '\n    return {"s.yaml": [value]}\n'
            )
            CASES[f"{cn}|{s}|{bn}"] = src
