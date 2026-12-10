"""What each part of a `match` pattern is matched against, for `secret_uses.refused_uses`.

A pattern takes its subject apart as an assignment target does. A sequence pattern reads the
items of a holder, a star in it holds the rest of them, and a mapping pattern reads a key. A
class pattern reads attributes the check does not model, so each of its parts carries what
the subject does. `captures` names what each capture binds, and `tests` names each pattern
that compares a secret or takes apart one that is no holder.
"""

import ast
from collections.abc import Callable, Iterable, Iterator

from renderer.builders.secret_kinds import Kind, item_kind, tracked

# What a holder of values of these kinds carries.
Holder = Callable[[Iterable[Kind | None]], Kind | None]
# What a key read from a value of this kind carries.
Read = Callable[[Kind | None, ast.expr], Kind | None]


def captures(
    pattern: ast.pattern, subject: Kind | None, holder: Holder, read: Read
) -> Iterator[tuple[ast.pattern, str, Kind | None]]:
    """Each capture in `pattern` matched against a value of `subject`, as (node, name, kind)."""
    for part, kind in _matched(pattern, subject, holder, read):
        if isinstance(part, ast.MatchAs | ast.MatchStar) and part.name:
            yield part, part.name, kind
        if isinstance(part, ast.MatchMapping) and part.rest:
            yield part, part.rest, holder([kind])


def tests(
    pattern: ast.pattern, subject: Kind | None, holder: Holder, read: Read
) -> Iterator[ast.pattern]:
    """Each part of `pattern` that compares a secret, or takes apart a secret no holder."""
    for part, kind in _matched(pattern, subject, holder, read):
        if not tracked(kind):
            continue
        if isinstance(part, ast.MatchValue | ast.MatchSingleton | ast.MatchClass):
            yield part
        elif isinstance(part, ast.MatchSequence | ast.MatchMapping):
            if kind is not Kind.HOLDER:
                yield part


def _matched(
    pattern: ast.pattern, kind: Kind | None, holder: Holder, read: Read
) -> Iterator[tuple[ast.pattern, Kind | None]]:
    yield pattern, kind
    for part, part_kind in _parts(pattern, kind, holder, read):
        yield from _matched(part, part_kind, holder, read)


def _parts(
    pattern: ast.pattern, kind: Kind | None, holder: Holder, read: Read
) -> list[tuple[ast.pattern, Kind | None]]:
    """Each pattern directly inside `pattern`, with what its value carries."""
    match pattern:
        case ast.MatchAs(pattern=ast.pattern() as inner):
            return [(inner, kind)]
        case ast.MatchOr(patterns=inner):
            return [(part, kind) for part in inner]
        case ast.MatchClass(patterns=inner, kwd_patterns=named):
            return [(part, kind) for part in [*inner, *named]]
        case ast.MatchSequence(patterns=inner):
            held = holder([kind])
            return [
                (part, held if isinstance(part, ast.MatchStar) else item_kind(held))
                for part in inner
            ]
        case ast.MatchMapping(keys=keys, patterns=inner):
            return [
                (part, read(kind, key)) for key, part in zip(keys, inner, strict=True)
            ]
    return []
