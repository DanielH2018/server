"""Orders the k8s services.

`toposort_containers` orders the renderer's entries by the map `build_k8s_dep_map` derives from
each role's templates or builder, and its entry. Every entry is a k8s service; the Pi's services deploy from
`compose_services` in its package.
"""

import ast
import functools
import heapq
import os
from collections.abc import Collection, Mapping, Sequence
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any

from lib.container_entry import gated
from lib.repo_paths import BUILDER_FILE, SCRIPTS

BUILDER_LIBRARY = SCRIPTS / "renderer" / "builders"


class DependencyCycle(ValueError):
    """Entries whose dependencies form a cycle, so no order exists."""


def toposort_containers[E: Mapping[str, Any]](
    containers_list: Sequence[E],
    deps_map: Mapping[str, Collection[str]],
) -> list[E]:
    """Topologically sort containers_list by a name -> [dependency names] map.

    Stable: ties within a topological level preserve the original list order.
    Deps not present in containers_list are silently ignored.
    Raises DependencyCycle if a dependency cycle is detected, and ValueError if two
    entries share a name.
    """
    position = {c["name"]: i for i, c in enumerate(containers_list)}
    repeated = sorted(
        {c["name"] for i, c in enumerate(containers_list) if position[c["name"]] != i}
    )
    if repeated:
        raise ValueError(f"Duplicate names in containers: {', '.join(repeated)}")
    sorter = TopologicalSorter(
        {
            name: sorted(dep for dep in deps_map.get(name, []) if dep in position)
            for name in position
        }
    )
    try:
        sorter.prepare()
    except CycleError as error:
        cycle = " -> ".join(error.args[1][::-1])
        raise DependencyCycle(f"Dependency cycle in containers: {cycle}") from error
    heap = [position[name] for name in sorter.get_ready()]
    heapq.heapify(heap)
    result = []
    while heap:
        entry = containers_list[heapq.heappop(heap)]
        result.append(entry)
        sorter.done(entry["name"])
        for name in sorter.get_ready():
            heapq.heappush(heap, position[name])
    return result


# A role writes `apiVersion: traefik.io/...` directly or via the shared `ingressroute.yml.j2`
# macro. The slash keeps out an RBAC rule's bare `traefik.io` API group, which needs no CRD
# to apply: crowdsec's jobs Role names it, and crowdsec must precede traefik. This scan alone
# is not enough: routes rendered from `k8s/templates/` leave no string in the role, so the
# entry's `hostname` is the first test.
_TRAEFIK_CRD_MARKERS = ("traefik.io/", "ingressroute.yml.j2")


# An edge onto every other entry, not list position; a role depending on one of these makes a cycle
# and `toposort_containers` raises.
K8S_APPLIES_LAST = {
    "netpol-baseline": (
        "its first task drains the rollouts queued earlier in its batch, then fences the "
        "namespace and probes the fence. The drain cannot wait for a role deployed after it, "
        "so every workload role must come before it (docs/adr/background/networkpolicy-slice-answers.md)."
    ),
}


def _entry_is_routed(container: Mapping[str, Any]) -> bool:
    """Whether a containers_list entry declares a Traefik route.

    The `hostname` key is the declaration: `ingressroute()` takes it as the host label, and an
    entry carrying one is a service someone reaches through the edge. It is the only routed
    test that survives a route rendered from `k8s/templates/ingressroute-default.yaml.j2`,
    which leaves nothing in the role for `_role_renders_traefik_crd` to find.

    It also claims an edge the templates never did, for a role whose route lives in traefik's
    own file provider rather than in an IngressRoute of its own -- livesync is the one, and its
    CLAUDE.md already states the dependency. An edge too many costs an ordering constraint that
    was already true; one too few applies a Traefik CRD before traefik owns the CRDs.
    """
    return bool(container.get("hostname"))


def _template_renders_traefik_crd(role_templates_dir: Path) -> bool:
    """Whether a k8s role's templates render a traefik.io object (see _TRAEFIK_CRD_MARKERS)."""
    try:
        names = os.listdir(role_templates_dir)
    except OSError:
        return False
    for name in names:
        if not name.endswith(".j2"):
            continue
        try:
            text = (role_templates_dir / name).read_text(encoding="utf-8")
        except OSError:
            continue
        if any(marker in text for marker in _TRAEFIK_CRD_MARKERS):
            return True
    return False


def _names_called(node: ast.AST) -> set[str]:
    """The name of each function `node` calls: `f` for `f(...)` and `mod.f(...)` alike."""
    names = set()
    for call in ast.walk(node):
        if isinstance(call, ast.Call):
            if isinstance(call.func, ast.Name):
                names.add(call.func.id)
            elif isinstance(call.func, ast.Attribute):
                names.add(call.func.attr)
    return names


def _spells_traefik_api(node: ast.AST) -> bool:
    return any(
        isinstance(c, ast.Constant)
        and isinstance(c.value, str)
        and c.value.startswith("traefik.io/")
        for c in ast.walk(node)
    )


def traefik_writers(library_sources: Sequence[str]) -> frozenset[str]:
    """Each builder-library function that returns a Traefik object, directly or by a call.

    Args:
        library_sources: The source of each module under `scripts/renderer/builders/`.
    """
    calls: dict[str, set[str]] = {}
    writers = set()
    for source in library_sources:
        for fn in ast.parse(source).body:
            if isinstance(fn, ast.FunctionDef):
                calls[fn.name] = _names_called(fn)
                if _spells_traefik_api(fn):
                    writers.add(fn.name)
    grown = True
    while grown:
        more = {name for name, called in calls.items() if called & writers}
        grown = not more <= writers
        writers |= more
    return frozenset(writers)


@functools.cache
def _library_traefik_writers() -> frozenset[str]:
    return traefik_writers(
        [p.read_text(encoding="utf-8") for p in sorted(BUILDER_LIBRARY.glob("*.py"))]
    )


def builder_writes_traefik_crd(source: str, writers: Collection[str]) -> bool:
    """Whether a role's `builder.py` writes a traefik.io object.

    It reads the builder's syntax and runs nothing, because the renderer derives this map
    before it renders a tag. A builder writes one when it spells a `traefik.io/` apiVersion
    itself or calls a library function in `writers`.
    """
    tree = ast.parse(source)
    return _spells_traefik_api(tree) or bool(_names_called(tree) & set(writers))


def _role_renders_traefik_crd(role_dir: Path) -> bool:
    """Whether a k8s role's templates, or its builder, render a traefik.io object."""
    builder = role_dir / BUILDER_FILE
    if builder.is_file():
        return builder_writes_traefik_crd(
            builder.read_text(encoding="utf-8"), _library_traefik_writers()
        )
    return _template_renders_traefik_crd(role_dir / "templates")


def build_k8s_dep_map(
    containers_list: Sequence[Mapping[str, Any]],
    k8s_roles: str | os.PathLike[str],
    applies_last: Collection[str] | None = None,
) -> dict[str, list[str]]:
    """Derive the k8s roles' dependency map.

    There is no hand-authored per-role dependency file, and no constraint rests on list
    position. Three rules are derived, which is what lets a new role's edges arrive for free:

      * every routed role depends on traefik -- routed meaning the entry declares a
        `hostname`, or the role's own templates or builder render a Traefik CRD
      * every gated entry (`lib.container_entry.gated`) depends on authelia
      * each K8S_APPLIES_LAST role (netpol-baseline) depends on every other entry outside
        that set, so it applies last wherever the list puts it

    Every other constraint is declared data: an explicit `depends_on:` list on the
    containers_list entry, unioned in below. traefik declares crowdsec, which no template
    carries; configarr declares sonarr and radarr, whose bare Service names it dials; and
    jellyfin declares dri-device-plugin, which advertises the `devic.es/dri`
    resource it requests.

    `k8s_roles` is the directory holding the k8s roles, whose templates the routed rule reads.

    Takes the FULL containers_list, never a `--role` subset. `cluster.bundle_ordering`
    generates every tag's `dependsOn` from this map, so a map built from a subset would give
    each role outside it no edges, and a tag's edges would depend on what else rendered.

    `applies_last` replaces K8S_APPLIES_LAST when given. The renderer never passes it; a test
    passes an empty dict to show the edge goes away with the dict.
    """
    applies_last = K8S_APPLIES_LAST if applies_last is None else applies_last
    dep_map = {}
    names = [c["name"] for c in containers_list]
    for c in containers_list:
        name = c["name"]
        deps = set(c.get("depends_on", []))
        if name in applies_last:
            deps.update(n for n in names if n not in applies_last)
        if gated(c) and name != "authelia":
            deps.add("authelia")
        if name != "traefik":
            if _entry_is_routed(c) or _role_renders_traefik_crd(Path(k8s_roles, name)):
                deps.add("traefik")
        dep_map[name] = sorted(deps)
    return dep_map
