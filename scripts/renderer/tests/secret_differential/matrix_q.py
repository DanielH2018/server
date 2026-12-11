"""Matrix q: holders of a secret's characters, unpacked, iterated and indexed."""

from matrix_common import builder

CASES = {
    "plain_name_unpack": builder("a, *r = plain(password)", "a"),
    "plain_item_unpack": builder('d["k"], *r = plain(password)'),
    "plain_item_for": builder('for d["k"] in plain(password):\n    pass'),
    "plain_name_for": builder("for a in plain(password):\n    pass", "a"),
    "plain_index": builder("a = plain(password)[0]", "a"),
    "star_display_name": builder("a, *r = [*text]", "a"),
    "star_display_item": builder('d["k"], *r = [*text]'),
    "star_display_only": builder("lst = [*text]", "lst"),
    "extend_name": builder("lst = []\nlst.extend(text)\na = lst[0]", "a"),
    "extend_item_unpack": builder('lst = []\nlst.extend(text)\nd["k"], *r = lst'),
    "update_set": builder("s = set()\ns.update(text)", "s"),
    "unwrap_item_for": builder(
        'for d["k"] in unwrap(ctx)["redis_password"]:\n    pass'
    ),
    "unwrap_name_for": builder(
        'for a in unwrap(ctx)["redis_password"]:\n    pass', "a"
    ),
}
