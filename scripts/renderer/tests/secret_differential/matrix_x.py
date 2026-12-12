"""Matrix x: holders of text x unpack, slice and iteration targets x contexts, role and library."""

import textwrap

HEAD = """from renderer.builders.shapes import plain, unwrap
from renderer.builders import shapes
def chars(t):
    return [*t]
def manifests(ctx):
    password = ctx["redis_password"]
    text = f"<{password}>"
    wtext = f"<{ctx}>"
    pair = [password, 1]
    d = {}
    lst = [0]
    box = d
    ext = []
    ext.extend(text)
    st = set()
    st.update(text)
    def chars0():
        return [*text]
"""

SOURCES = {
    "text": "text",
    "wtext": "wtext",
    "pair": "pair",
    "star_list": "[*text]",
    "star_tuple": "(*text,)",
    "star_set": "{*text}",
    "star_list_w": "[*wtext]",
    "star_mixed": "[*text, password]",
    "plain_pw": "plain(password)",
    "plain_text": "plain(text)",
    "unwrap_item": 'unwrap(ctx)["redis_password"]',
    "extended": "ext",
    "updated": "st",
    "local_fn": "chars0()",
    "closed_fn": "chars(text)",
    "comp_over_chars": "[c for c in [*text]]",
    "ifexp_both": '([*text] if ctx["a"] else [*text])',
    "ifexp_pw": '([*text] if ctx["a"] else [password])',
    "boolop": "([*text] or [])",
    "walrus": "(w := [*text])",
    "double_star": "[*[*text]]",
    "ifexp_plain": '(plain(password) if ctx["a"] else pair)',
    "walrus_plain": "(w := plain(password))",
}

TARGETS = {
    "item_star": ('d["k"], *r = {v}', "d"),
    "item_single": ('d["k"], = {v}', "d"),
    "item_list": ('[d["k"], s] = {v}', "d"),
    "item_starred_only": ('*d["k"], = {v}', "d"),
    "item_nested": ('(s, (d["k"], t)) = (1, {v})', "d"),
    "item_keyname": ('k = "a"\nd[k], *r = {v}', "d"),
    "item_chain_assign": ('x = d["k"], *r = {v}', "d"),
    "for_item": ('for d["k"] in {v}:\n    pass', "d"),
    "for_item_tuple": ('for d["k"], s in {v}:\n    pass', "d"),
    "for_item_star": ('for *d["k"], in {v}:\n    pass', "d"),
    "comp_item": ('held = [1 for d["k"] in {v}]', "d"),
    "genexp_item": ('list(1 for d["k"] in {v})', "d"),
    "dictcomp_item": ('held = {{1: 1 for d["k"] in {v}}}', "d"),
    "slice_assign": ("lst[0:1] = {v}", "lst"),
    "slice_unpack": ("lst[0:1], s = {v}", "lst"),
    "slice_ann": ("lst[0:1]: list = {v}", "lst"),
    "slice_for": ("for lst[0:1] in {v}:\n    pass", "lst"),
    "aug_item": ('d["k"] = []\nd["k"] += {v}', "d"),
    "aug_slice": ("lst[0:1] += {v}", "lst"),
    "async_for_item": (
        'async def af():\n    async for d["k"] in {v}:\n        pass\naf()',
        "d",
    ),
    "async_comp_item": (
        'async def af():\n    return [1 async for d["k"] in {v}]\naf()',
        "d",
    ),
    "name_star": ("a, *r = {v}", "a"),
    "name_for": ("for a in {v}:\n    pass", "a"),
    "name_index": ("a = {v}[0]", "a"),
    "attr_star": ("box.text, *r = {v}", "box"),
}


def ind(s, n=1):
    return textwrap.indent(s, "    " * n)


CONTEXTS = {
    "fn": lambda s, v: s.format(v=v),
    "nested_fn": lambda s, v: "def inner():\n" + ind(s.format(v=v)) + "\ninner()",
    "cls_method": lambda s, v: (
        "class C:\n    def m(self):\n" + ind(s.format(v=v), 2) + "\nC().m()"
    ),
    "helper_param": lambda s, v: (
        "def helper(v):\n" + ind(s.format(v="v")) + f"\nhelper({v})"
    ),
}

CASES = {}
for mode, entry in (("role", "manifests"), ("lib", None)):
    for cn, ctxf in CONTEXTS.items():
        for sn, sv in SOURCES.items():
            for tn, (tt, ship) in TARGETS.items():
                body = ctxf(tt, sv)
                src = HEAD + ind(body) + f'\n    return {{"secret.yaml": [{ship}]}}\n'
                CASES[f"{mode}|{cn}|{sn}|{tn}"] = (src, entry)
