"""The variables one k8s role's templates render with, built from the git tree alone.

`render_context` layers role defaults, `estate/vars.yml` and `k8s/vars.yml` in Ansible's
precedence, and adds `services` and `hosts`. This module adds two things on top:

- `services` is the toposorted view: `k8s/services.yml` sorted with `toposort_containers`,
  and templates read that order (homepage tiles, scrape jobs).
- The stub file's variables go over every layer, as `-e @FILE` extra vars do.

Typical usage example:

    ctx = template_context(K8S_ROLES / "littlelink", load_stubs(Path("/tmp/r1-stubs.yml")))
"""

from pathlib import Path

from lib import yaml_fast
from lib.json_types import as_object
from lib.container_entry import ContainerEntry
from lib.estate import REPO_INVENTORY, Inventory
from lib.render_context import render_context
from lib.render_guard import StrictChainableUndefined
from lib.repo_paths import K8S_ROLES, SECRETS


from renderer.template_filters.secret_stubs import homelab_stub_keys
from renderer.template_filters.toposort import build_k8s_dep_map, toposort_containers

SECRETS_FILE = SECRETS / "secrets.yml"


def secret_keys(secrets: Path = SECRETS_FILE) -> list[str]:
    """The secret key names a render replaces, read from the ciphertext file's keys alone."""
    return homelab_stub_keys(
        as_object(yaml_fast.safe_load(secrets.read_text()), str(secrets))
    )


def load_stubs(path: Path) -> dict:
    """The variables of a stub file that `shadow_diff.py stubs` wrote."""
    return as_object(yaml_fast.safe_load(path.read_text()) or {}, str(path))


def sorted_services(
    entries: tuple[ContainerEntry, ...],
) -> tuple[ContainerEntry, ...]:
    """`entries` in the order the templates read them, toposorted."""
    return tuple(
        toposort_containers(entries, build_k8s_dep_map(entries, str(K8S_ROLES)))
    )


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
    # STUB or None, so a template that reads it stops the render. Not `strict=True`: a built-image
    # pin reads `k8s_built_image_tags`, which `task_inputs` derives per role after this layer.

    def resolve(overrides: dict) -> dict:
        return render_context(
            role_dir,
            overrides=overrides,
            inventory=inventory,
            base={},
            undefined_cls=StrictChainableUndefined,
        )

    first = resolve(stubs)
    # The sorted view goes in as an override, above every file layer, so a default that reads
    # `services` resolves against the view too. It sorts the resolved entries: an entry's
    # value may be Jinja (nut's `ups` param).
    return resolve({**stubs, "services": sorted_services(first["services"])})
