"""Writes a document the renderer built as YAML that Flux and kubectl read back unchanged.

PyYAML writes YAML 1.1, and the readers on the cluster side resolve plain scalars by go-yaml's
rules. The two disagree on which plain scalars are strings. `05094468` is a string to PyYAML,
because a leading zero means octal and 8 and 9 are not octal digits, so it writes the value
without quotes. go-yaml reads the integer 5094468, and a string field that holds it, such as a
container's env value, fails the API server's schema. On 2026-11-27 a role's `digest8` was
`05094468`, its snapshot Job failed Flux's dry run, and the promotion set `DEPLOY_HOLD`. About
1.6% of 8-hex digests have such a shape.

`dump`, `dump_all` and `dump_manifests` quote every string go-yaml would not read as a string.
`dump` and `dump_all` write every other scalar as `yaml.safe_dump` does, and single-quote
the strings they quote. `dump_manifests` lays a document out for a reader of the text: it
double-quotes the strings it quotes, writes a multi-line string as a `|` block and folds no
scalar. Every module of `renderer_lib` writes YAML through them, which the
`renderer-lib-writes-yaml-through-manifest-yaml` census row checks. `dump_manifests` is the
writer of a role builder's documents (`renderer.builders.role`). libyaml writes all three,
and `dump_as_flux` alone uses PyYAML's own writer.
"""

import re
from collections.abc import Iterable

import yaml

# go-yaml (kubectl, Flux) resolves `y`/`n`, `1e3`, `0o17` and `0900` as non-strings where
# PyYAML writes them plain.
GO_YAML_NON_STRING = re.compile(
    r"""
    (?: y|Y|yes|Yes|YES|n|N|no|No|NO
      | true|True|TRUE|false|False|FALSE
      | on|On|ON|off|Off|OFF
      | null|Null|NULL|~
      | [-+]?(?:\.[0-9]+|[0-9][0-9_]*(?:\.[0-9_]*)?)(?:[eE][-+]?[0-9]+)?
      | [-+]?0[xX][0-9a-fA-F_]+
      | [-+]?0[oO][0-7_]+
      | [-+]?0[bB][01_]+
      | [-+]?\.(?:inf|Inf|INF)
      | \.(?:nan|NaN|NAN)
    )
    """,
    re.VERBOSE,
)


class _Dumper(yaml.CSafeDumper):
    pass


class _FluxDumper(yaml.SafeDumper):
    pass


# PyYAML quotes a string whose plain form would resolve to another type, in the style it
# picks for any such string. Resolving these shapes too is what quotes them, and it leaves
# the text of every string PyYAML already quoted as it was.
for _dumper in (_Dumper, _FluxDumper):
    _dumper.add_implicit_resolver(
        "tag:yaml.org,2002:float",
        re.compile(rf"^(?:{GO_YAML_NON_STRING.pattern})$", re.VERBOSE),
        None,
    )


def dump(document: object, *, width: int | None = None) -> str:
    """One document as YAML, its keys in the order given.

    Args:
        document: The document to write.
        width: The column a long scalar folds at, for a caller whose reader compares lines.
    """
    return yaml.dump(document, Dumper=_Dumper, sort_keys=False, width=width)


def dump_all(documents: Iterable[object]) -> str:
    """Several documents as one YAML stream, each one's keys in the order given."""
    return yaml.dump_all(documents, Dumper=_Dumper, sort_keys=False)


class _ManifestDumper(_Dumper):
    pass


def represent_str(
    dumper: yaml.representer.SafeRepresenter, data: str
) -> yaml.ScalarNode:
    """A string as a manifest writes it: a `|` block, a double-quoted scalar or a plain one.

    A multi-line string is a block. A string go-yaml would not read as one, such as `8080`
    or `false`, is double-quoted, the form the role templates write it in.
    """
    if "\n" in data:
        style = "|"
    elif GO_YAML_NON_STRING.fullmatch(data):
        style = '"'
    else:
        style = None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_ManifestDumper.add_representer(str, represent_str)
_FluxDumper.add_representer(str, represent_str)


def dump_as_flux(document: object) -> str:
    """One resource as kustomize-controller writes it for Flux to substitute into.

    The controller serialises each resource through JSON and go-yaml v2 before it substitutes
    (`AsYAML`), so the template's scalar styles are gone. go-yaml v2 picks each string's style
    as `represent_str` does, sorts the keys, writes non-ASCII as is, and folds a long scalar at
    80 columns. Measured against the pinned flux CLI v2.9.6 on every placement in nine roles'
    renders: the text this returns broke exactly the values `flux build` broke, fold positions
    included. A bump of the flux pin can change the serialiser, and `flux_probe`'s placement
    cases fail when it does. libyaml's writer was not measured, so `_FluxDumper` is PyYAML's.
    """
    return yaml.dump(
        document, Dumper=_FluxDumper, sort_keys=True, width=80, allow_unicode=True
    )


def dump_manifests(documents: Iterable[object]) -> str:
    """A role builder's documents as one YAML stream, laid out for a reader of the text.

    A multi-line string is a `|` block, so a payload reads as the file it is. No scalar
    folds, so a guard that reads the render by line finds a long value whole.
    """
    return yaml.dump_all(documents, Dumper=_ManifestDumper, sort_keys=False, width=4096)
