"""Matrix wr: binders x sources x six placements, in a class body and outside one."""

from matrix_common import builder

SOURCES = {
    "computed_key": "ctx[k]",
    "get_computed": "ctx.get(k)",
    "ctx": "ctx",
    "dict_ctx": "dict(ctx)",
    "spread_ctx": "{**ctx}",
    "copy_ctx": "ctx.copy()",
    "secret": "password",
    "text": "text",
    "holder": "pair",
    "port": 'ctx["port"]',
    "literal": '"x"',
}
LIB_SOURCES = {"param": "secret", "written": 'f"<{secret}>"', "literal": '"x"'}

BINDERS = {
    "assign": "y = {v}",
    "annassign": "y: str = {v}",
    "augassign": 'y = ""\ny += {v}',
    "unpack": "y, z = {v}, 1",
    "unpack_list": "[y, z] = [{v}, 1]",
    "star": "*y, z = {v}, 1",
    "chain": "y = w = {v}",
    "for": "for y in [{v}]:\n    pass",
    "for_values": "for y in {v}.values():\n    pass",
    "for_tuple": "for y, z in [({v}, 1)]:\n    pass",
    "walrus": "(y := {v})",
    "walrus_in_list": "[(y := {v})]",
    "walrus_if": "if (y := {v}):\n    pass",
    "match_bare": "match {v}:\n    case y:\n        pass",
    "match_as": "match {v}:\n    case _ as y:\n        pass",
    "match_seq": "match [{v}]:\n    case [y]:\n        pass",
    "match_star": "match [1, {v}]:\n    case [_, *y]:\n        pass",
    "match_map": 'match {{"k": {v}}}:\n    case {{"k": y}}:\n        pass',
    "match_rest": 'match {{"k": {v}}}:\n    case {{**y}}:\n        pass',
    "match_or": "match [{v}]:\n    case [y] | [y, _]:\n        pass",
    "default_walrus": "def m(x=keep([(y := {v})])):\n    return 1",
    "kwdefault_walrus": "def m(*, x=keep([(y := {v})])):\n    return 1",
    "lambda_walrus": "f = lambda x=keep([(y := {v})]): 1",
    "decorator_walrus": "@keep([(y := {v})])\ndef m():\n    return 1",
    "comprehension": "held = [1 for y in [{v}]]",
    "with_none": "y = None\ny = {v}",
    "ifexp": "y = {v} if ctx['a'] else {v}",
    "subscript_store": 'y = {{}}\ny["k"] = {v}',
    "append": "y = []\ny.append({v})",
    "nested_unpack": "(y, z), q = ({v}, 1), 2",
    "try": "try:\n    y = {v}\nexcept Exception:\n    pass",
}


def indent(text, by):
    return "".join(" " * by + line + "\n" for line in text.splitlines())


def place(placement, stmt):
    if placement == "class":
        return "class C:\n" + indent(stmt, 4), "C.y"
    if placement == "nested_class":
        return "class O:\n    class C:\n" + indent(stmt, 8), "O.C.y"
    if placement == "class_if":
        return "class C:\n    if True:\n" + indent(stmt, 8), "C.y"
    if placement == "method":
        return "class C:\n    def g(self):\n" + indent(
            stmt, 8
        ) + "        return y\n", "C().g()"
    if placement == "function":
        return stmt + "\n", "y"
    return "def g():\n" + indent(stmt, 4) + "    return y\n", "g()"


PLACEMENTS = [
    "class",
    "nested_class",
    "class_if",
    "method",
    "function",
    "nested_function",
]
KEEP = "def keep(v):\n    return 1\n"

CASES = {}
for bname, binder in BINDERS.items():
    for pl in PLACEMENTS:
        for sname, source in SOURCES.items():
            code, ship = place(pl, binder.format(v=source))
            body = (
                'k = "redis_" + ctx["suffix"]\n'
                + KEEP
                + code
                + f'value = f"{{{ship}}}".upper()'
            )
            CASES[f"role|{pl}|{bname}|{sname}"] = builder(body, "value")
        for sname, source in LIB_SOURCES.items():
            code, ship = place(pl, binder.format(v=source))
            src = "def keep(v):\n    return 1\ndef f(secret):\n" + indent(code, 4)
            src += f'    return f"{{{ship}}}".upper()\n'
            CASES[f"lib|{pl}|{bname}|{sname}"] = (src, None)
