"""The variables one k8s role's templates render with, built from the git tree alone.

`render_context` layers role defaults, `estate/vars.yml` and `k8s/vars.yml` in Ansible's
precedence, and adds `services`, in the order `k8s/services.yml` lists them, and `hosts`. This
module lays each secret's stub or sentinel over every layer, as `-e @FILE` extra vars do.

Typical usage example:

    ctx = template_context(K8S_ROLES / "littlelink", stub_vars())
"""

from pathlib import Path

from lib.estate import REPO_INVENTORY, Inventory
from lib.render_context import render_context
from lib.render_guard import StrictChainableUndefined


def template_context(
    role_dir: Path,
    stubs: dict,
    inventory: Inventory = REPO_INVENTORY,
) -> dict:
    """The context `role_dir`'s templates render with.

    Args:
        role_dir: The role directory, `k8s/roles/<tag>`.
        stubs: Each secret's stub or sentinel, laid over every layer.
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
