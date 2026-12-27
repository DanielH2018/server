"""Which debs of a shared package a merge changes, and whether a host installs one of them.

`host_wait.host_targets` renders each shared package under `hosts/packages/` at the merge
commit and at its first parent. A render holds one deb per directory with an `nfpm.yaml`: the
package root for an `arch: all` package, and `<arch>/` for each architecture of a package with
tools (`renderer_lib/host_tools.py`). The builder compares and publishes each of those
directories on its own, so a change confined to one architecture's deb publishes nothing a host
of another architecture installs, and a landing that waited on that host would end `deferred`.

Typical usage example (`host_targets`'s, for each host whose own render is unchanged):

    changed = {"homelab-tools": changed_arches(new_tools, old_tools)}
    via = changed_installs("daniel-pi0", pi_tree, changed)
"""

import re
from pathlib import PurePosixPath

from lib import yaml_fast
from lib.json_types import as_list

HostTree = dict[str, tuple[str, int, bytes]]
NFPM = "nfpm.yaml"
# The Debian architecture of each host with a `hosts/<host>/package.yml`. A host missing here
# counts as installing every architecture's deb, so the landing waits on it rather than skipping.
HOST_ARCHES = {
    "daniel-box": "amd64",
    "daniel-pi0": "arm64",
    "daniel-pi5": "arm64",
    "daniel-server": "amd64",
}
# The arch of a deb every host installs, and of a changed file no `nfpm.yaml` claims.
ALL = "all"


def depends_of(tree: HostTree) -> set[str]:
    """The package names a rendered tree's `nfpm.yaml` depends on, without version bounds."""
    entry = tree.get(NFPM)
    if entry is None:
        return set()
    spec = yaml_fast.safe_load(entry[2].decode())
    if not isinstance(spec, dict):
        return set()
    return {
        re.split(r"[\s(]", str(dep).strip(), maxsplit=1)[0]
        for dep in as_list(spec.get("depends") or [], "nfpm.yaml depends")
    }


def changed_arches(new: HostTree, old: HostTree) -> set[str]:
    """The `arch` of each deb whose files differ between two renders of one shared package.

    A deb present on one side only counts as changed. A changed file under no `nfpm.yaml`'s
    directory, or a deb whose `nfpm.yaml` names no arch, counts as `ALL`, so the landing waits
    on every dependent host rather than skipping one.
    """
    debs = {
        PurePosixPath(key).parent
        for key in new.keys() | old.keys()
        if PurePosixPath(key).name == NFPM
    }
    after, before = _by_deb(new, debs), _by_deb(old, debs)
    return {
        _arch(after.get(deb) or before[deb], deb)
        for deb in after.keys() | before.keys()
        if after.get(deb) != before.get(deb)
    }


def changed_installs(
    host: str, tree: HostTree, changed: dict[str, set[str]]
) -> frozenset[str]:
    """The shared packages whose changed deb `host`, whose rendered package is `tree`, installs.

    Args:
        host: The inventory host name. `HOST_ARCHES` gives its architecture; a host it does
            not name installs every architecture's deb.
        tree: The host's package as rendered at the merge commit.
        changed: `changed_arches` for each shared package whose render differs.
    """
    arch = HOST_ARCHES.get(host)
    return frozenset(
        name
        for name in depends_of(tree)
        if (arches := changed.get(name)) and (arch is None or arches & {ALL, arch})
    )


def _by_deb(
    tree: HostTree, debs: set[PurePosixPath]
) -> dict[PurePosixPath | None, HostTree]:
    """`tree` split by the deepest deb directory holding each path; None for a path under none."""
    groups: dict[PurePosixPath | None, HostTree] = {}
    for key, entry in tree.items():
        parents = set(PurePosixPath(key).parents)
        owner = max(debs & parents, key=lambda deb: len(deb.parts), default=None)
        groups.setdefault(owner, {})[key] = entry
    return groups


def _arch(files: HostTree, deb: PurePosixPath | None) -> str:
    entry = files.get(str(deb / NFPM)) if deb is not None else None
    spec = yaml_fast.safe_load(entry[2].decode()) if entry else None
    arch = spec.get("arch") if isinstance(spec, dict) else None
    return arch if isinstance(arch, str) and arch else ALL
