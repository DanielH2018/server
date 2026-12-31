"""The host-membership census row: no `"<host>.<tld>" in x`, which CodeQL reads as a URL check."""

import ast
import re

from _row_table import Census, Subject, tracked

# Close to what CodeQL matches, not to what a valid hostname is.
HOST_SHAPED = re.compile(
    r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*\.(io|com|net|org|local|dev|lan)$"
)
# Parsing every tracked module is most of this row's time, and few hold such a literal.
_MAY_HOLD_ONE = re.compile(r"\.(io|com|net|org|local|dev|lan)[\"']")


def _host_membership_offence(subject: Subject) -> list[str]:
    if not _MAY_HOLD_ONE.search(subject.text):
        return []
    try:
        tree = ast.parse(subject.text)
    except SyntaxError:
        return []
    return [
        f"line {node.lineno}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Compare)
        and isinstance(node.left, ast.Constant)
        and isinstance(node.left.value, str)
        and HOST_SHAPED.match(node.left.value)
        and any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops)
    ]


NO_HOST_SHAPED_MEMBERSHIP = Census(
    name="no-host-shaped-membership-literal",
    reason=(
        'CodeQL\'s py/incomplete-url-substring-sanitization fires on `"<host>.<tld>" in x` '
        "and cannot tell a substring check on a URL from exact membership in a collection, "
        'which is what this repo writes. On a collection write `any(x == "<host>" for x in '
        "seq)`; on a URL, parse it and compare the host. On rendered text `in` is right: "
        "match a surrounding anchor with a regex, or add the file to `allow` with the reason."
    ),
    files=lambda: tracked("*.py"),
    offence=_host_membership_offence,
    red=(
        Subject("a.py", 'assert "backups.longhorn.io" in calls\n'),
        Subject("b.py", 'assert "www.local.example.com" not in fqdns\n'),
    ),
    green=(
        Subject("a.py", 'assert any(c == "backups.longhorn.io" for c in calls)\n'),
        Subject("b.py", 'assert "delete" in argv\n'),
        Subject("c.py", 'assert host in {"a.longhorn.io"}\n'),
    ),
    min_matches=100,
    must_find=frozenset({"tests/_helpers.py"}),
)
