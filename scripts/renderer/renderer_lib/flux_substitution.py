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

import yaml

from lib import yaml_fast
from renderer.renderer_lib.manifest_yaml import dump_as_flux
from renderer.renderer_lib.placeholders import references, strings, substitute

# PyYAML's constructors raise ValueError or OverflowError on a plain scalar shaped like an
# impossible date or time, such as `2001-13-40`. Either counts as a breakage, fail closed.
_UNREADABLE = (yaml.YAMLError, ValueError, OverflowError)


def breakages(document: object, key: str, value: str) -> list[str] | None:
    """The fields of `document` that Flux would not publish whole with `value` for `key`.

    Args:
        document: One parsed resource of a placeholder render, its references as `${key}`.
        key: The key to judge. A reference to any other keeps its text.
        value: The key's value.

    Returns:
        Each field's dotted path, or None when Flux's build of the resource fails.
    """
    values = {key: value}
    try:
        published = yaml_fast.safe_load(substitute(dump_as_flux(document), values))
    except _UNREADABLE:
        return None
    changed = _differences(document, _substituted(document, values), published, "")
    return sorted(
        field
        for field, node in changed
        if any(key in references(string) for string in strings(node))
    )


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
    if (
        isinstance(placed, dict)
        and isinstance(want, dict)
        and isinstance(got, dict)
        and want.keys() == got.keys()
    ):
        # `want` was built from `placed` in order, so the two share their key order.
        for (key, value), sub in zip(placed.items(), want, strict=False):
            field = f"{path}.{key}" if path else str(key)
            yield from _differences(value, want[sub], got[sub], field)
    elif (
        isinstance(placed, list)
        and isinstance(want, list)
        and isinstance(got, list)
        and len(want) == len(got)
    ):
        for i, (p, w, g) in enumerate(zip(placed, want, got, strict=True)):
            yield from _differences(p, w, g, f"{path}[{i}]")
    else:
        yield path or ".", placed
