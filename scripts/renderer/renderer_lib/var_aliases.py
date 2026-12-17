"""Rule 5's vars-file clause.

A key could reach a template through a variable whose value names it, and every template that
transformed the variable would then transform the key. `vars_file_refusals` closes that path:
no Jinja string in the k8s roles' `defaults/main.yml` or the vars files may name a
secret key, bare or through a `vars` lookup. A template reads a key by its own name, where the
template clause judges it.

`jinja_aliases.py` holds the template clause.

`docs/deploy/homelab-render.md` is the operator's page, and
`docs/archive/render/r2-secret-placeholders.md` the plan.
"""

from collections.abc import Iterable
from pathlib import Path

import jinja2
from jinja2 import nodes

from lib import yaml_fast
from lib.estate import REPO_INVENTORY
from lib.jinja_strings import jinja_strings
from lib.repo_paths import K8S_ROLES
from renderer.renderer_lib.jinja_uses import lookup_argument, vars_lookup


def rule5_var_files() -> list[Path]:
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
        argument = vars_lookup(node)
        if isinstance(argument, nodes.Const):
            if argument.value in keys:
                yield argument.value, "vars lookup in a vars file"
        elif argument is not None:
            yield lookup_argument(argument), "non-literal vars lookup in a vars file"
