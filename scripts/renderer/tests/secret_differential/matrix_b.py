"""Matrix b: stores of a secret into names, items, slices and attributes, in each scope.

Generated statement x target x context rows, plus hand-written stores, fillers and aliases.
"""

import textwrap

PRELUDE = """from renderer.builders import shapes
CACHE = {}
def store():
    return CACHE
def manifests(ctx):
    password = ctx["redis_password"]
    pair = [password, 1]
    d = {}
    box = d
"""
EPILOGUE = '    return {"secret.yaml": [1]}\n'


def builder(body):
    return PRELUDE + textwrap.indent(body, "    ") + "\n" + EPILOGUE


def ind(s, n=1):
    return textwrap.indent(s, "    " * n)


CONTEXTS = {
    "fn": lambda s: s,
    "fn_if": lambda s: 'if ctx["a"]:\n' + ind(s),
    "nested_fn": lambda s: "def inner():\n" + ind(s) + "\ninner()",
    "cls": lambda s: "class C:\n" + ind(s),
    "cls_if": lambda s: 'class C:\n    if ctx["a"]:\n' + ind(s, 2),
    "cls_else": lambda s: (
        'class C:\n    if ctx["a"]:\n        pass\n    else:\n' + ind(s, 2)
    ),
    "cls_try": lambda s: (
        "class C:\n    try:\n" + ind(s, 2) + "\n    except Exception:\n        pass"
    ),
    "cls_except": lambda s: (
        "class C:\n    try:\n        pass\n    except Exception:\n" + ind(s, 2)
    ),
    "cls_finally": lambda s: (
        "class C:\n    try:\n        pass\n    finally:\n" + ind(s, 2)
    ),
    "cls_with": lambda s: 'class C:\n    with open("x"):\n' + ind(s, 2),
    "cls_while": lambda s: 'class C:\n    while ctx["a"]:\n' + ind(s, 2),
    "cls_for_body": lambda s: "class C:\n    for _i in [1]:\n" + ind(s, 2),
    "cls_match": lambda s: (
        'class C:\n    match ctx["a"]:\n        case 1:\n' + ind(s, 3)
    ),
    "cls_nested": lambda s: "class C:\n    class D:\n" + ind(s, 2),
    "cls_method": lambda s: "class C:\n    def m(self):\n" + ind(s, 2),
    "fn_in_cls_nested_fn": lambda s: (
        "class C:\n    def m(self):\n        def inner():\n"
        + ind(s, 3)
        + "\n        inner()"
    ),
}

STATEMENTS = {
    "assign": "{t} = {v}",
    "ann": "{t}: object = {v}",
    "aug": "{t} += [{v}]",
    "tuple": "{t}, spare = {v}, 1",
    "tuple_pair": "{t}, spare = pair",
    "list": "[spare, {t}] = [1, {v}]",
    "star": "spare, *{t} = 1, {v}",
    "star_pair": "*{t}, spare = pair",
    "nested_tuple": "(spare, ({t}, spare2)) = (1, ({v}, 2))",
    "nested_pair": "(spare, ({t}, spare2)) = (1, pair)",
    "chain": "other = {t} = {v}",
    "for": "for {t} in [{v}]:\n    pass",
    "for_tuple": "for {t}, spare in [pair]:\n    pass",
    "for_star": "for spare, *{t} in [pair]:\n    pass",
    "comp": "held = [1 for {t} in [{v}]]",
    "comp_tuple": "held = [1 for {t}, spare in [pair]]",
    "setcomp": "held = {{1 for {t} in [{v}]}}",
    "genexp_expr": "list(1 for {t} in [{v}])",
}

TARGETS = {
    "name": ("x", False),
    "item": ('d["k"]', False),
    "item2": ('d["k"]["j"]', False),
    "slice": ("d[0:1]", False),
    "attr": ("box.text", True),
    "attr2": ("box.a.b", True),
    "call_item": ('store()["k"]', True),
    "call_attr": ("store().text", True),
    "list_item": ('[d][0]["k"]', True),
    "attr_item": ('box.text["k"]', True),
    "item_attr": ('d["k"].text', True),
    "ifexp_item": ('(d if ctx["a"] else d)["k"]', True),
    "dictattr_item": ('box.__dict__["text"]', True),
    "vars_item": ('vars(box)["text"]', True),
}

CASES = {}
for cn, wrap in CONTEXTS.items():
    for sn, st in STATEMENTS.items():
        for tn, (t, _bad) in TARGETS.items():
            s = st.format(t=t, v="password")
            CASES[f"gen|{cn}|{sn}|{tn}"] = builder(wrap(s))

HAND = {
    # Filler calls: the method-call twin of a store.
    "filler_on_call": "store().append(password)\nvalue = CACHE[0].upper()",
    "filler_on_call_item": 'store().setdefault("k", password)\nvalue = CACHE["k"].upper()',
    "filler_on_attr": "box.items_list.append(password)\nvalue = shapes.items_list[0].upper()",
    "filler_update_attr": 'box.data.update({"k": password})',
    # Aliases: a rooted name standing for an unrooted object.
    "alias_call": 'dd = store()\ndd["k"] = password\nvalue = CACHE["k"].upper()',
    "alias_dict": 'dd = box.__dict__\ndd["text"] = password\nvalue = shapes.text.upper()',
    "alias_list": 'lst = [CACHE]\nlst[0]["k"] = password\nvalue = CACHE["k"].upper()',
    # Class-body binders other than stores.
    "cls_walrus_list": "class C:\n    [y := password]\nvalue = C.y.upper()",
    "cls_walrus_expr": "class C:\n    (y := password)\nvalue = C.y.upper()",
    "cls_match_capture": "class C:\n    match pair:\n        case [y, _]:\n            pass\nvalue = C.y.upper()",
    "cls_match_capture_star": "class C:\n    match pair:\n        case [*y]:\n            pass\nvalue = C.y[0].upper()",
    "cls_with_as": "class C:\n    with pair as y:\n        pass",
    "cls_import": "class C:\n    import os\n    y = password",
    "cls_global": "class C:\n    global G\n    G = password",
    "cls_delete_then": "class C:\n    y = 1\n    del y",
    "cls_name_read": "class C:\n    y = pair\nvalue = C.y[0].upper()",
    # with-as onto attributes and unrooted items.
    "with_attr": "with pair as box.text:\n    pass",
    "with_call_item": 'with pair as store()["k"]:\n    pass',
    # walrus inside a slice of a target.
    "walrus_in_slice_target": 'd[(k := "a")], spare = pair\nvalue = k',
    # Key names in a target.
    "key_name_in_for": 'k = "a"\nfor d[k] in pair:\n    pass\nvalue = d.get(k)',
    "key_name_read": 'k = "a"\nfor d[k] in pair:\n    pass\nvalue = f"{k}"',
    # Read-backs after a store under a name.
    "readback_item_upper": 'for d["k"] in pair:\n    pass\nvalue = d["k"].upper()',
    "readback_get": 'for d["k"] in pair:\n    pass\nvalue = d.get("k").upper()',
    "readback_fstring_holder": 'for d["k"] in pair:\n    pass\nvalue = f"{d}"',
    "readback_item_slice": "lst = [0]\nfor lst[0] in pair:\n    pass\nvalue = lst[0][1:]",
    "readback_items": 'd["k"], spare = pair\nfor key, val in d.items():\n    value = val.upper()',
    # Async forms.
    "async_for_attr": "async def f():\n    async for box.text in agen(pair):\n        pass",
    "async_comp_attr": "async def f():\n    return [1 async for box.text in agen(pair)]",
    # Lambda in class body with a comprehension.
    "cls_lambda_comp": "class C:\n    f = lambda: [x for x in pair]",
    # Comprehension in a class body binding a local only.
    "cls_comp_local": "class C:\n    held = [x for x in pair]",
    # Tuple-unpack onto attribute with no secret in that position (fail-closed check).
    "tuple_attr_secret_elsewhere": "value, box.text = password, 1",
    # Derived ctx copy stored on an attribute.
    "derived_on_attr": 'box.text = dict(ctx)\nvalue = box.text["redis_password"].upper()',
    "derived_for_attr": "for box.text in ctx.values():\n    pass",
}
for n, b in HAND.items():
    CASES["hand|" + n] = builder(b)

MORE = {
    "filler_list_display": "[CACHE][0].append(password)\nvalue = CACHE[0].upper()",
    "filler_call_item": 'store()["k"].append(password)',
    "filler_boolop": "(CACHE or d).append(password)\nvalue = CACHE[0].upper()",
    "async_for_attr_plain": "async def f():\n    async for box.text in pair:\n        pass\nf()",
    "async_for_cls": "async def f():\n    class C:\n        async for y in pair:\n            pass\nf()",
    "written_attr_tuple": 'text = f"<{password}>"\nbox.text, spare = text, 1',
    "written_call_item_for": 'text = f"<{password}>"\nfor store()["k"] in [text]:\n    pass',
    "written_cls_if": 'text = f"<{password}>"\nclass C:\n    if ctx["a"]:\n        y = text\nvalue = C.y.upper()',
    "written_alias_call": 'text = f"<{password}>"\ndd = store()\ndd["k"] = text\nvalue = CACHE["k"].upper()',
    "written_filler_call": 'text = f"<{password}>"\nstore().append(text)\nvalue = CACHE[0].upper()',
    "written_cls_walrus": 'text = f"<{password}>"\nclass C:\n    [y := text]\nvalue = C.y.upper()',
    "written_cls_match": 'text = f"<{password}>"\nclass C:\n    match [text]:\n        case [y]:\n            pass\nvalue = C.y.upper()',
    "item2_plain_dict": 'd["k"] = {}\nd["k"]["j"] = password',
    "cls_type_alias_free": "class C:\n    y = 1",
    "starred_name_store_holder": "*rest, = pair\nvalue = rest",
    "method_self_tuple": "class C:\n    def m(self, v):\n        self.text, spare = v, 1\nC().m(password)",
}
for n, b in MORE.items():
    CASES["more|" + n] = builder(b)
