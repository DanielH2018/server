"""Rule 5's check of the vars files: no Jinja string in them names a secret key.

The runtime check of `builders/isolation.py` hands each builder a token for every secret,
and it can only do so when no other variable carries a secret's value. A role default or an
inventory value whose Jinja names a key would carry it: the parent evaluates the defaults
with the real values, so the builder would read the value under a name that is no secret.
`vars_file_refusals` refuses that. No Jinja string in the k8s roles' `defaults/main.yml` or
the vars files may name a secret key, bare or through a `vars` lookup.

`docs/deploy/homelab-render.md` is the operator's page.
"""

from collections.abc import Iterable
from pathlib import Path

import jinja2
from jinja2 import nodes

from lib import yaml_fast
from lib.estate import REPO_INVENTORY
from lib.jinja_strings import jinja_strings
from lib.repo_paths import K8S_ROLES


def secret_var_files() -> list[Path]:
    """The k8s roles' `defaults/main.yml` and every vars file."""
    return sorted([*K8S_ROLES.glob("*/defaults/main.yml"), *REPO_INVENTORY.var_files()])


def var_tag(path: Path) -> str:
    """The role a defaults file belongs to, or `vars`."""
    return path.parent.parent.name if path.parent.name == "defaults" else "vars"


def vars_file_refusals(
    keys: frozenset[str], files: list[Path], env: jinja2.Environment
) -> list[tuple[Path, str, str]]:
    """`(file, key, "variable: form")` for each secret key a Jinja string in `files` names.

    A string names a key when it reads the key as a variable or through a literal
    `lookup('vars', ...)`. A non-literal `vars` lookup counts as naming its argument, because
    nothing shows which variable it reads.
    """
    refused = []
    for path in files:
        data = yaml_fast.safe_load(path.read_text()) or {}
        for name, value in data.items() if isinstance(data, dict) else ():
            for text in jinja_strings(value):
                refused += [
                    (path, key, f"{name}: {form}")
                    for key, form in _named_keys(env.parse(text), keys)
                ]
    return refused


def _named_keys(
    tree: nodes.Template, keys: frozenset[str]
) -> Iterable[tuple[str, str]]:
    for node in tree.find_all((nodes.Name, nodes.Call)):
        if isinstance(node, nodes.Name) and node.ctx == "load" and node.name in keys:
            yield node.name, "named in a vars file"
            continue
        argument = _vars_lookup(node)
        if isinstance(argument, nodes.Const):
            if argument.value in keys:
                yield argument.value, "vars lookup in a vars file"
        elif argument is not None:
            yield _lookup_argument(argument), "non-literal vars lookup in a vars file"


def _vars_lookup(node: nodes.Node) -> nodes.Expr | None:
    """The argument of `lookup('vars', X)` when `node` is that call."""
    if (
        isinstance(node, nodes.Call)
        and isinstance(node.node, nodes.Name)
        and node.node.name == "lookup"
        and len(node.args) > 1
        and isinstance(node.args[0], nodes.Const)
        and node.args[0].value == "vars"
    ):
        return node.args[1]
    return None


def _lookup_argument(node: nodes.Node) -> str:
    """The source text of a `vars` lookup's argument: a name, attribute or constant subscript."""
    if isinstance(node, nodes.Name):
        return node.name
    if isinstance(node, nodes.Getattr):
        return f"{_lookup_argument(node.node)}.{node.attr}"
    if isinstance(node, nodes.Getitem) and isinstance(node.arg, nodes.Const):
        return f"{_lookup_argument(node.node)}[{node.arg.value!r}]"
    if isinstance(node, nodes.Const):
        return repr(node.value)
    return f"<{type(node).__name__}>"
