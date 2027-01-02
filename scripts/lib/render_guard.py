#!/usr/bin/env python3
"""The Ansible inventory, read without Ansible.

The plaintext-YAML loader, the host and service readers (``host_files``, ``k8s_services``) and
the numbered-source dumper that the render checks print on a failure. The path anchors come
from ``repo_paths.py`` and are re-exported here for the callers that already import them from
this module.
"""

import copy
import functools
import sys
from pathlib import Path

from lib import yaml_fast
from lib.git import git
from lib.container_entry import ContainerEntry, parse_containers_list
from lib.inventory_lists import K8S_HOST, host_names, host_vars_file
from lib.repo_paths import (
    HOST_VARS,
    K8S_SERVICES,
    REPO,
)

__all__ = [
    "HOST_VARS",
    "K8S_HOST",
    "REPO",
]


def load_yaml(path: Path) -> dict:
    """A YAML mapping, or ``{}`` for a missing, empty or non-mapping file.

    Every caller indexes the result as a dict, so a file whose top level is a list or a
    scalar returns ``{}`` rather than leaking through to a ``TypeError`` several calls later.

    Raises:
        yaml_fast.UnparsableYaml: the file does not load.
    """
    if not path.is_file():
        return {}
    # A copy, so callers cannot mutate the cached value.
    return copy.deepcopy(_parsed_mapping(path.read_text()))


# Keyed on the text, not the path, so an edit between two renders reaches the second.
@functools.lru_cache(maxsize=512)
def _parsed_mapping(text: str) -> dict:
    loaded = yaml_fast.parse_yaml(text)
    return loaded if isinstance(loaded, dict) else {}


def dump_numbered(text: str) -> None:
    for i, line in enumerate(text.splitlines(), 1):
        print(f"  {i:3d}| {line}", file=sys.stderr)


def host_files(host_vars: Path = HOST_VARS) -> list[Path]:
    """Every host's vars file, in ``host_names`` order.

    The ``host_vars`` argument stays a parameter because every caller's tests inject a
    ``tmp_path`` through it.
    """
    return [host_vars_file(name, host_vars) for name in host_names(host_vars)]


def copy_host_files(dest: Path, host_vars: Path = HOST_VARS) -> Path:
    """Copy every vars file under `host_vars` into `dest`, keeping its path; return `dest`.

    That is the every-host ``vars.yml`` and each ``<host>/vars.yml``, ``_example`` included.
    A test edits the copy and points an ``Inventory`` at it, without copying the packages.
    """
    for src in [*host_vars.glob("vars.yml"), *host_vars.glob("*/vars.yml")]:
        target = dest / src.relative_to(host_vars)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(src.read_bytes())
    return dest


def host_layer(host_vars: Path, host: str) -> dict:
    """`host`'s own vars file, ``{}`` for a host without one."""
    return load_yaml(host_vars_file(host, host_vars))


def k8s_services(path: Path = K8S_SERVICES) -> tuple[ContainerEntry, ...]:
    """The entries of the service list `path`, every k8s service, in file order.

    Raises:
        container_entry.ContainerEntryError: an entry is malformed.
    """
    return parse_containers_list(load_yaml(path).get("containers_list"))


# As git names it: `git show` and `git ls-tree` address a path in a tree, not on disk.
SERVICES_IN_TREE = K8S_SERVICES.relative_to(REPO).as_posix()


def k8s_services_at(ref: str, cwd: Path) -> tuple[ContainerEntry, ...]:
    """The entries of ``k8s/services.yml`` AT ``ref``, read with git.

    A PR that adds a role and its service entry together is the case a checkout answers
    wrongly: the entry is in no tree until the tick fast-forwards, so the role reads as one
    nobody registered (``land_lib/classify.py`` carries the argument). Raises
    ``CalledProcessError`` on an unreadable ref or a ref without the file, and
    ``yaml_fast.UnparsableYaml`` on a file that does not load at ``ref``, and
    ``ContainerEntryError`` on a malformed entry at ``ref``.
    """
    loaded = yaml_fast.parse_yaml(
        git("show", f"{ref}:{SERVICES_IN_TREE}", cwd=cwd).stdout
    )
    return parse_containers_list(
        (loaded if isinstance(loaded, dict) else {}).get("containers_list")
    )


def service_tags_at(ref: str, cwd: Path) -> set[str]:
    """Every name that selects a service AT ``ref``."""
    return {entry.name for entry in k8s_services_at(ref, cwd)}
