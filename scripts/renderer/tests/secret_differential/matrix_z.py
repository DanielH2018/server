"""Matrix z: text reaching an unpack through a wrapper, a library parameter or a class body."""

from matrix_common import builder

LIB = """def helper(p):
    d = {}
    lst = [0]
"""


def library(body: str, ship: str = "d") -> tuple[str, None]:
    """A library module whose `helper` runs `body` after `LIB`, then returns `ship`."""
    lines = "".join("    " + line + "\n" for line in body.splitlines())
    return LIB + lines + f"    return [{ship}]\n", None


CASES = {
    "text_ifexp": builder('d["k"], *r = (text if ctx["a"] else text)'),
    "text_walrus": builder('d["k"], *r = (w := text)'),
    "text_boolop": builder('d["k"], *r = (text or "")'),
    "text_localfn": builder('def t():\n    return text\nd["k"], *r = t()'),
    "text_closed_param": builder('def t(v):\n    d["k"], *r = v\nt(text)'),
    "text_tuple_star_name": builder("x, *y = *text,", "x"),
    "text_tuple_star_item": builder('d["k"], *y = *text,'),
    "async_for_text_item": builder(
        'async def af():\n    async for d["k"] in text:\n        pass\naf()'
    ),
    "lib_param_written_unpack": library('d["k"], *r = f"<{p}>"'),
    "lib_param_unpack": library('d["k"], *r = p'),
    "lib_param_star_display": library('d["k"], *r = [*f"<{p}>"]'),
    "lib_param_name_star_display": library('a, *r = [*f"<{p}>"]', "a"),
    "cls_match_text_upper": builder(
        "class C:\n    match [text]:\n        case [y]:\n            pass\n"
        "value = C.y.upper()",
        "value",
    ),
    "extend_text_ship_char": builder(
        'lst2 = []\nlst2.extend(text)\nvalue = f"{lst2[0]}"', "value"
    ),
    "star_text_ship_char": builder('value = f"{[*text][0]}"', "value"),
    "plain_ship_char": builder('value = f"{plain(password)[0]}"', "value"),
}
