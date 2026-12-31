"""The variables one k8s role's templates render with, built from the git tree alone.

`render_context` layers role defaults, `estate/vars.yml` and `k8s/vars.yml` in Ansible's
precedence, and adds `services`, in the order `k8s/services.yml` lists them, and `hosts`. This
module lays the stub file's variables over every layer, as `-e @FILE` extra vars do.

Typical usage example:

    ctx = template_context(K8S_ROLES / "littlelink", load_stubs(Path("/tmp/r1-stubs.yml")))
"""

from pathlib import Path

from lib import yaml_fast
from lib.json_types import as_object
from lib.estate import REPO_INVENTORY, Inventory
from lib.render_context import render_context
from lib.render_guard import StrictChainableUndefined


def load_stubs(path: Path) -> dict:
    """The variables of a stub file that `shadow_diff.py stubs` wrote."""
    return as_object(yaml_fast.safe_load(path.read_text()) or {}, str(path))


def template_context(
    role_dir: Path,
    stubs: dict,
    inventory: Inventory = REPO_INVENTORY,
) -> dict:
    """The context `role_dir`'s templates render with.

    Args:
        role_dir: The role directory, `k8s/roles/<tag>`.
        stubs: The stub file's variables, laid over every layer.
        inventory: Where the inventory files live; the repo's own unless a test says not.
    """
    # No BASE_CONTEXT: its stubs would fill in a name no file holds. Under the strict class a
    # variable whose value names an undefined one is left undefined rather than resolved to
    # STUB or None, so a template that reads it stops the render.
    return render_context(
        role_dir,
        overrides=stubs,
        inventory=inventory,
        base={},
        undefined_cls=StrictChainableUndefined,
    )
