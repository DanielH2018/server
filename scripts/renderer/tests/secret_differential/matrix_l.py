"""Matrix l: a library function's copy of a parameter, by holder, read and landing."""

import textwrap

# Each builds a value from the parameters `p` and `q`.
COPIES = {
    "param": "p",
    "dict": "dict(p)",
    "copy": "p.copy()",
    "spread": "{**p}",
    "spread_extra": '{**p, "x": 1}',
    "dictcomp": "{k: v for k, v in p.items()}",
    "copy_copy": "copy.copy(p)",
    "dict_kwargs": "dict(**p)",
    "chain": "collections.ChainMap(p)",
    "list_values": "list(p.values())",
    "nested_display": '{"all": p}["all"]',
    "nested_keyword": 'dict(all=p)["all"]',
    "list_display": "[p, q]",
    "list_star": "[*p, *q]",
    "sorted": "sorted(p)",
    "with_secret": 'dict(p, pw=p["redis_password"])',
    "or_default": "p or {}",
    "and_key": "key and p",
}

# Each holds `{c}` under the expression its second item names.
HOLDERS = {
    "inline": ("", "({c})"),
    "bound": ("held = {c}", "held"),
    "update": ("held = {{}}\nheld.update({c})", "held"),
    "ior": ("held = {{}}\nheld |= {c}", "held"),
    "returned": ("def copied(p, q):\n    return {c}\nheld = copied(p, q)", "held"),
    "stored": ("held = {{}}\nheld[key] = {c}", "held[key]"),
}

# Each reads a value from what `{h}` names.
READS = {
    "computed": "{h}[key]",
    "get": "{h}.get(key)",
    "written": '{h}[f"{{key}}"]',
    "secret_key": '{h}["redis_password"]',
    "literal": '{h}["port"]',
    "index": "{h}[0]",
    "whole": "{h}",
}

# Each lands what `{r}` reads.
ENDINGS = {
    "fstr_upper": 'f"{{{r}}}".upper()',
    "upper": "{r}.upper()",
    "fstr": 'f"{{{r}}}"',
    "ship": "{r}",
    "fstr_call": 'foo(f"{{{r}}}")',
    "compare": '{r} == "x"',
}


# Each loops `v` over the values of what `{t}` names.
LOOPS = {
    "values_loop": "for v in {t}.values():",
    "values_name_loop": "vs = {t}.values()\nfor v in vs:",
    "sorted_values_loop": "for v in sorted({t}.values()):",
    "list_values_loop": "for v in list({t}.values()):",
    "enumerate_items_loop": "for _, (k, v) in enumerate({t}.items()):",
    "or_values_loop": "for v in {t}.values() or []:",
}


def _function(lines: list[str]) -> str:
    body = "\n".join(line for line in lines if line)
    return (
        "import collections, copy\n"
        "def text(p, q, key):\n" + textwrap.indent(body, "    ") + "\n"
    )


CASES = {}
for cname, copied in COPIES.items():
    for hname, (setup, held) in HOLDERS.items():
        prelude = setup.format(c=copied)
        target = held.format(c=copied)
        for ename, ending in ENDINGS.items():
            for rname, read in READS.items():
                landed = ending.format(r=read.format(h=target))
                body = [prelude, f"return {landed}"]
                CASES[f"{cname}|{hname}|{rname}|{ename}"] = (_function(body), None)
            for lname, loop in LOOPS.items():
                body = [
                    prelude,
                    "out = []",
                    loop.format(t=target),
                    f"    out.append({ending.format(r='v')})",
                    "return out",
                ]
                CASES[f"{cname}|{hname}|{lname}|{ename}"] = (_function(body), None)
CASES["issue"] = (
    'def text(ctx, key):\n    return f"{dict(ctx)[key]}".upper()\n',
    None,
)
