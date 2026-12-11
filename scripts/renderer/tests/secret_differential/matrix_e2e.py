"""Matrix e2e: a secret's characters unpacked or sliced into a holder, then shipped."""

from matrix_common import builder

CASES = {
    "plain_item_unpack_ship": builder(
        'd["k"], *r = plain(password)\nvalue = f"{d[\'k\']}"', "value"
    ),
    "plain_item_for_ship": builder(
        'for d["k"] in plain(password):\n    break\nvalue = f"{d[\'k\']}"', "value"
    ),
    "plain_name_unpack_ship": builder(
        'a, *r = plain(password)\nvalue = f"{a}"', "value"
    ),
    "star_item_unpack_ship": builder(
        'd["k"], *r = [*text]\nvalue = f"{d[\'k\']}"', "value"
    ),
    "plain_slice_ship": builder(
        'lst = [0]\nlst[0:1] = plain(password)\nvalue = f"{lst[0]}"', "value"
    ),
}
