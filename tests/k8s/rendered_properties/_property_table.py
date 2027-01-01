"""The row type and checker `test_rendered_properties.py` runs over the rendered k8s manifests.

A policy-shaped guard is one selector, one predicate and named members that stop the census
passing over nothing. Written as its own file, each one restated the render loop, the members,
the offender report and the red-proof pair. Here they are a `Property` row: the selector and the
predicate are the row's own code, and everything else is this module's once. The verdict
itself is `_row_table.verdict`, which the textual census rows share.

What a row buys over a file:

- **The subject leaving fails the row.** A selector that matches nothing reports
  `subject gone: delete this row` rather than passing over an empty census. That is the
  retirement rule in `.claude/rules/python-layout.md`, enforced instead of remembered.
- **The named members are data.** `must_find` names the members a row exists for, so a broken
  selector fails and the failure says which one went.
- **The red proof is mandatory.** A row cannot be built without `red` (a subject the predicate
  must flag) and `green` (one it must pass), and the table test runs both for every row. A
  predicate with several ways to fail lists the rest in `more_red`, one fixture per way, and
  the shapes it must still accept in `more_green`.
- **An exemption carries its reason, and a stale one fails.** `allow` maps a key to why it is
  exempt; a key that no longer matches, or no longer offends, is reported for removal.

Run: uv run pytest tests/k8s/rendered_properties/test_rendered_properties.py
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from _k8s_render import rendered_docs
from _row_table import verdict

Selector = Callable[[str, str, dict], Iterable[tuple[str, dict]]]

# (role, subject) -> None when the property holds, a reason when it does not.
Predicate = Callable[[str, dict], str | None]


@dataclass(frozen=True)
class Property:
    name: str
    reason: str
    select: Selector
    offence: Predicate
    # Fixtures as (role, subject). `red` must be flagged and `green` must pass.
    red: tuple[str, dict]
    green: tuple[str, dict]
    more_red: tuple[tuple[str, dict], ...] = ()
    more_green: tuple[tuple[str, dict], ...] = ()
    must_find: frozenset[str] = frozenset()
    allow: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    source: Callable[[], Iterable[tuple[str, str, dict]]] = rendered_docs


def check(
    prop: Property, docs: Iterable[tuple[str, str, dict]] | None = None
) -> list[str]:
    """Every problem `prop` has, or [] when it holds.

    `docs` defaults to the row's `source`; the harness's own tests pass a hand-built list.
    """
    found: set[str] = set()
    offenders = []
    for role, tpl, doc in prop.source() if docs is None else docs:
        for key, subject in prop.select(role, tpl, doc):
            found.add(key)
            reason = prop.offence(role, subject)
            if reason is not None:
                offenders.append((key, f"{role}/{tpl} [{key}]: {reason}"))
    return verdict(
        prop.name,
        prop.reason,
        found,
        offenders,
        must_find=prop.must_find,
        allow=prop.allow,
    )
