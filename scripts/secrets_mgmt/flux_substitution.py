"""Which secret values Flux's substitution would publish changed, judged where the render puts them.

kustomize-controller substitutes `postBuild.substitute` values into each resource's serialised
text (`manifest_yaml.dump_as_flux`) and parses the result. A value survives when that parse
equals the placeholder document with each reference replaced inside its strings. Anything else
is a breakage: a ` #` that starts a comment and cuts the value short, a `: ` that fails the
build, a `'` inside a single-quoted scalar, or trailing spaces where a long scalar folds. No
list of characters is involved, and every scalar style the serialiser picks is read as Flux
reads it, block scalars included.

Only Flux's layer is judged. A value Flux publishes whole can still break a config file held
in a string, which the app parses itself.

The reader here is PyYAML, a YAML 1.1 reader, where Flux reads with go-yaml v2. The two type
a whole plain scalar differently, so `lib.plain_scalar.refused` stays the judge of a value that
is a field's whole value.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass

import yaml

from lib import yaml_fast
from renderer.renderer_lib.manifest_yaml import dump_as_flux
from renderer.renderer_lib.placeholders import references, substitute

# PyYAML's constructors raise ValueError or OverflowError on a plain scalar shaped like an
# impossible date or time, such as `2001-13-40`. Either counts as a breakage, fail closed.
_UNREADABLE = (yaml.YAMLError, ValueError, OverflowError)


@dataclass(frozen=True, order=True)
class Breakage:
    """One key whose value Flux would not publish whole in one resource.

    Attributes:
        key: The key.
        field: The dotted path of the field its value changes, or None when Flux's build
            of the resource fails.
    """

    key: str
    field: str | None


def breakages(document: object, values: Mapping[str, str]) -> list[Breakage]:
    """The keys of `values` that Flux's substitution would not publish whole in `document`.

    Every value is substituted at once, so a run that two adjacent values form is caught. A
    changed field that references several keys names only those whose value alone changes
    it, so a sound value is not blamed for a broken neighbour. It names them all when none
    does alone.

    Args:
        document: One parsed resource of a placeholder render, its references as `${key}`.
        values: The value of each key to judge. A reference to any other name keeps its text.
    """
    text = dump_as_flux(document)
    changed = _changed_fields(document, text, values)
    if changed is None:
        return _failing(text, values)
    alone: dict[str, dict[str, set[str]] | None] = {}

    def breaks_alone(key: str, field: str) -> bool:
        if key not in alone:
            alone[key] = _changed_fields(document, text, {key: values[key]})
        fields = alone[key]
        return fields is None or field in fields

    found = set()
    for field, keys in changed.items():
        culprits = {key for key in keys if len(keys) == 1 or breaks_alone(key, field)}
        found.update(Breakage(key, field) for key in culprits or keys)
    return sorted(found, key=lambda b: (b.key, b.field or ""))


def _changed_fields(
    document: object, text: str, values: Mapping[str, str]
) -> dict[str, set[str]] | None:
    """Each field Flux would publish changed, with the keys of `values` it references.

    None when Flux's build fails, that is when the substituted `text` does not parse.
    """
    try:
        published = yaml_fast.safe_load(substitute(text, values))
    except _UNREADABLE:
        return None
    fields: dict[str, set[str]] = {}
    for field, node in _differences(
        document, _substituted(document, values), published, ""
    ):
        keys = fields.setdefault(field, set())
        keys.update(
            key
            for string in _strings(node)
            for key in references(string)
            if key in values
        )
    return fields


def _failing(text: str, values: Mapping[str, str]) -> list[Breakage]:
    """The keys whose value alone fails the parse, or every key when none does alone."""
    alone = []
    for key in sorted(values):
        try:
            yaml_fast.safe_load(substitute(text, {key: values[key]}))
        except _UNREADABLE:
            alone.append(key)
    return [Breakage(key, None) for key in alone or sorted(values)]


def _substituted(node: object, values: Mapping[str, str]) -> object:
    """`node` with each string, mapping keys included, as Flux's substitution leaves it."""
    if isinstance(node, dict):
        return {
            _substituted(k, values): _substituted(v, values) for k, v in node.items()
        }
    if isinstance(node, list):
        return [_substituted(v, values) for v in node]
    if isinstance(node, str):
        return substitute(node, values)
    return node


def _differences(
    placed: object, want: object, got: object, path: str
) -> Iterator[tuple[str, object]]:
    """Each smallest part of `placed` whose substitution `want` differs from `got`, by path."""
    if want == got:
        return
    if isinstance(placed, dict) and isinstance(want, dict) and isinstance(got, dict):
        if want.keys() != got.keys():
            yield path or ".", placed
            return
        # `want` was built from `placed` in order, so the two share their key order.
        for (key, value), sub in zip(placed.items(), want, strict=False):
            field = f"{path}.{key}" if path else str(key)
            yield from _differences(value, want[sub], got[sub], field)
        return
    if (
        isinstance(placed, list)
        and isinstance(got, list)
        and isinstance(want, list)
        and len(want) == len(got)
    ):
        for i, (p, w, g) in enumerate(zip(placed, want, got, strict=True)):
            yield from _differences(p, w, g, f"{path}[{i}]")
        return
    yield path or ".", placed


def _strings(node: object) -> Iterator[str]:
    """Every string in `node`, mapping keys included."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _strings(key)
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)
    elif isinstance(node, str):
        yield node
