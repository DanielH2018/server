"""Matrix c: each binder in a class body, crossed with each kind of value it binds."""

from matrix_common import builder

ROLE_VALUES = {
    "computed_key": 'ctx["redis_" + ctx["suffix"]]',
    "ctx": "ctx",
    "dict_ctx": "dict(ctx)",
    "spread_ctx": "{**ctx}",
    "secret": "password",
    "text": "text",
    "holder": "pair",
    "port": 'ctx["port"]',
    "literal": '"x"',
}
LIB_VALUES = {"param": "secret", "written": 'f"<{secret}>"', "literal": '"x"'}

BINDERS = {
    "assign": "class C:\n    y = {v}",
    "annassign": "class C:\n    y: str = {v}",
    "augassign": 'class C:\n    y = ""\n    y += {v}',
    "for": "class C:\n    for y in [{v}]:\n        pass",
    "for_values": "class C:\n    for y in {v}.values():\n        pass",
    "walrus": "class C:\n    (y := {v})",
    "match_bare": "class C:\n    match {v}:\n        case y:\n            pass",
    "match_seq": "class C:\n    match [{v}]:\n        case [y]:\n            pass",
    "match_map": 'class C:\n    match {{"k": {v}}}:\n        case {{"k": y}}:\n            pass',
    "default_walrus": (
        "def keep(v):\n    return 1\nclass C:\n"
        "    def m(self, x=keep([(y := {v})])):\n        return 1"
    ),
    "lambda_walrus": (
        "def keep(v):\n    return 1\nclass C:\n    f = lambda x=keep([(y := {v})]): 1"
    ),
    "decorator_walrus": (
        "def keep(v):\n    return 1\nclass C:\n"
        "    @keep([(y := {v})])\n    def m(self):\n        return 1"
    ),
    "comprehension": "class C:\n    held = [1 for y in [{v}]]",
    "nested": "class O:\n    class C:\n        y = {v}",
    "unpack": "class C:\n    y, z = {v}, 1",
}


def ship(binder):
    return "O.C.y" if binder == "nested" else "C.y"


CASES = {}
for bname, binder in BINDERS.items():
    for vname, value in ROLE_VALUES.items():
        body = (
            'k = "redis_" + ctx["suffix"]\n'
            + binder.format(v=value)
            + f'\nvalue = f"{{{ship(bname)}}}".upper()'
        )
        CASES[f"role_{bname}_{vname}"] = builder(body, "value")
    for vname, value in LIB_VALUES.items():
        inner = binder.format(v=value)
        src = (
            "def f(secret):\n"
            + "".join("    " + line + "\n" for line in inner.splitlines())
            + f'    return f"{{{ship(bname)}}}".upper()\n'
        )
        CASES[f"lib_{bname}_{vname}"] = (src, None)
CASES["issue_role"] = (
    "def manifests(ctx):\n"
    '    k = "redis_" + ctx["suffix"]\n'
    "    class C:\n        y = ctx[k]\n"
    '    value = f"{C.y}".upper()\n'
    '    return {"a": [value]}\n'
)
CASES["issue_lib"] = (
    'def f(secret):\n    class D:\n        k = secret\n    return f"{D.k}".upper()\n',
    None,
)
