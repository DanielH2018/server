"""The settings renovate.json gives a group through a rule that matches on the group's name.

A `matchJsonata` rule reads the groupName the rules before it set, as Renovate hands each
matcher the config built so far. Both guard trees read that here: the Renovate guards under
`scripts/tests/` and the deploy guards under `tests/deploy/`.
"""

import re

# The one `matchJsonata` shape renovate.json holds. `$string` turns the null groupName of an
# ungrouped dep into text, which a bare `$contains` refuses with an error.
_GROUP_CONTAINS = re.compile(r"\$contains\(\$string\(groupName\), '([^']*)'\)")


def group_matches(expressions: list[str], group_name: str | None) -> bool:
    """Whether a rule's `matchJsonata` selects a dep whose group so far is `group_name`.

    Raises:
        ValueError: An expression is not `$contains($string(groupName), '…')`, which is all this
            reads.
    """
    for expression in expressions:
        match = _GROUP_CONTAINS.fullmatch(expression)
        if match is None:
            raise ValueError(f"matchJsonata {expression!r} is not a groupName test")
        if match[1] in (group_name or ""):
            return True
    return False


def group_settings(rule: dict, rules: list[dict]) -> dict:
    """`rule`'s own fields, plus what each later rule matching its groupName sets on the group."""
    settings = dict(rule)
    for later in rules[rules.index(rule) + 1 :]:
        if "matchJsonata" in later and group_matches(
            later["matchJsonata"], rule.get("groupName")
        ):
            settings |= {
                key: value
                for key, value in later.items()
                if key not in ("description", "matchJsonata")
            }
    return settings
