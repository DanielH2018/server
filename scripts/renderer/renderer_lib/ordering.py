"""The generated `dependsOn` of the bundle's Kustomizations (D4.2).

Every edge is generated, never hand-written, from the rendered objects and an `Ordering`
that `cluster.bundle_ordering` reads from the service entries:

- a tag depends on its `build_k8s_dep_map` edges. An edge to a name that is no k8s tag fails
  the render, because it would name a Kustomization that does not exist;
- a tag with a `traefik.io/` object in any of its directories depends on `traefik`, which
  waits on the CRDs;
- a `K8S_APPLIES_LAST` tag also depends on the `<tag>-deferred` of every tag outside
  `K8S_APPLIES_LAST`, as `build_k8s_dep_map` leaves two such tags unordered;
- a tag with a document in `k8s_namespace`, in any of its directories, depends on the shared
  kind `homelab-namespace`, which creates that Namespace and its LimitRange (D5 step 30);
- `<tag>-deferred` depends on `<tag>`, and on the role that creates a namespace one of its
  documents names;
- `<tag>-snapshot` inherits `<tag>`'s edges (C3), and `<tag>` then depends on it, so the role
  applies only after its snapshot is taken (D5.2a). `<tag>-prepull` does the same, so the role
  applies only after its images are on the node. The two are siblings, never a chain,
  so the longer of them, not their sum, sits on the path. `<tag>-precheck`, the role's own
  pre-apply checks, does the same, so a failing check holds the role. It also depends
  on the role that creates a namespace one of its documents names, as `<tag>-deferred` does.
  `<tag>-verify` depends on the tag's last Kustomization: `<tag>-deferred` when the tag
  renders one, `<tag>` otherwise (D5.1a1). It also depends on the last Kustomization of each
  tag its role names in `flux_verify_after`, so its Jobs probe
  that tag's rolled workload rather than the one it replaces;
- an edge to a Kustomization that a suspended tag owns is dropped, and the annotation `homelab/suspended-deps` lists it, because Flux would hold the dependent at
  `DependencyNotReady` until the resume (C3 *Suspension*, D5.1b). `drop_suspended` is the one step.
  D5.3b2's `soak` keeps no edge at all, and `soak.py` routes every tag's
  Kustomizations through this step so its annotation names the suspended ones.

`substitution` decides which Kustomizations substitute, and so which take the `cluster-vars`
edge. `bundle.py` adds that edge and fails the render on a cycle, because Flux would
hold every Kustomization on it at `DependencyNotReady`. `lib/tag_kinds.py` defines the per-tag
kinds. `ships_jobs` reads which roles call for `<tag>-verify` and which for
`<tag>-precheck`. A role's `flux_cronjob_gates`, `flux_verify_after`, `flux_prepull_timeout`
and `flux_prepull_workloads` are `lib.k8s_roles.RoleDefaults` fields. Like `bundle.py`, this module imports
neither Ansible nor Jinja. docs/deploy/flux-deploy-plane.md, *Ordering: `dependsOn`*, is the
operator's view.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from pathlib import Path


from lib.container_entry import ContainerEntry, gated
from lib.k8s_roles import WHOLE_DURATION
from lib.repo_paths import K8S_ROLES, builder_defines
from lib.tag_kinds import (
    DEFERRED,
    PRECHECK,
    TAG_KINDS,
    VERIFY,
    Edge,
    TagKind,
    split_kind,
)
from renderer.renderer_lib.documents import parse_documents
from renderer.renderer_lib.namespace import HOMELAB_NAMESPACE

# So a hung Job fails on its own deadline before Flux reports a bare timeout.
VERIFY_DEADLINE_MARGIN_S = 60

# Each depends on every other entry, so it applies last wherever the list puts it. A fence that
# applies over a workload whose own change has not rolled refuses that workload's callers
# (docs/adr/background/networkpolicy-slice-answers.md).
K8S_APPLIES_LAST = frozenset({"netpol-baseline"})

TRAEFIK = "traefik"
TRAEFIK_API_GROUP = "traefik.io/"

# Comma-separated, sorted edges a `dependsOn` leaves out because the tag's role sets
# `flux_suspend: true`; each returns on the first render after resume.
SUSPENDED_DEPS = "homelab/suspended-deps"


@dataclass(frozen=True)
class Edges:
    """One Kustomization's generated edges, before the `cluster-vars` one.

    Attributes:
        kept: The names its `dependsOn` lists.
        suspended: The Kustomizations of suspended tags it would otherwise depend on.
            `SUSPENDED_DEPS` lists them.
    """

    kept: frozenset[str] = frozenset()
    suspended: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Ordering:
    """What the bundle reads to write `dependsOn`, read by a caller that may import Ansible.

    Attributes:
        deps: Each deploy tag mapped to the names `build_k8s_dep_map` gives it, built from the
            full k8s `containers_list`. Its keys are every k8s tag, so an edge may name a
            tag outside the render, and an edge to any other name fails the render.
        applies_last: The `K8S_APPLIES_LAST` tags.
        namespace_roles: Each namespace a role creates mapped to that role.
        suspended: The tags whose role sets `flux_suspend: true`, read over every k8s
            role so a `--role` subset drops the same edges. An edge to any of their
            Kustomizations is dropped and annotated (`drop_suspended`).
        workload_namespace: `k8s_namespace`, whose Namespace the shared kind
            `homelab-namespace` creates. A tag with a document in it depends on that kind.
            None generates no such edge.
        verify_after: Each tag mapped to the other tags its `<tag>-verify` waits on, from
            its role's `flux_verify_after` (`RoleDefaults.verify_after`).
    """

    deps: Mapping[str, Iterable[str]] = field(default_factory=dict)
    applies_last: frozenset[str] = frozenset()
    namespace_roles: Mapping[str, str] = field(default_factory=dict)
    suspended: frozenset[str] = frozenset()
    workload_namespace: str | None = None
    verify_after: Mapping[str, Iterable[str]] = field(default_factory=dict)


NO_EDGES = Edges()
NO_ORDERING = Ordering()


def build_k8s_dep_map(entries: Sequence[ContainerEntry]) -> dict[str, list[str]]:
    """Each service entry's name mapped to the names it depends on, read from the entries alone.

    - An entry's `depends_on` list, for a constraint nothing else states.
    - Every gated entry (`lib.container_entry.gated`) depends on authelia. Without the edge the
      IngressRoute applies cleanly and the route answers 500, because Traefik resolves a
      middleware at request time.
    - Each `K8S_APPLIES_LAST` entry depends on every entry outside that set.

    `kustomization_edges` adds the `traefik` edge, which it reads from the rendered objects.

    Takes the FULL containers_list, never a `--role` subset, so a tag's edges do not depend on
    what else renders.
    """
    names = [entry["name"] for entry in entries]
    dep_map = {}
    for entry in entries:
        name = entry["name"]
        deps = set(entry.get("depends_on", []))
        if name in K8S_APPLIES_LAST:
            deps.update(n for n in names if n not in K8S_APPLIES_LAST)
        if gated(entry) and name != "authelia":
            deps.add("authelia")
        dep_map[name] = sorted(deps)
    return dep_map


def ships_jobs(tag: str, kind: TagKind, roles: Path = K8S_ROLES) -> bool:
    """Whether `tag`'s role ships Jobs of `kind`, which calls for `<tag>-verify` or `<tag>-precheck`.

    A role ships them from its builder's `verify(ctx)` or `precheck(ctx)`. The renderer and
    the publish census read this one function, so the directory one writes and the
    Kustomization the other allows agree.

    Raises:
        ValueError: `kind` is no kind a builder writes.
    """
    if kind.builder_entry is None:
        raise ValueError(f"{kind.suffix} is written by no builder function")
    return builder_defines(roles / tag, kind.builder_entry)


def verify_timeout(files: Mapping[str, str], default: str) -> str:
    """`<tag>-verify`'s or `<tag>-precheck`'s Kustomization `timeout`, given its files.

    It is `default` unless a Job there sets an `activeDeadlineSeconds` within
    `VERIFY_DEADLINE_MARGIN_S` of it, and then that deadline plus the margin. A gate Job keeps
    its CronJob's deadline (`cronjob_gate.py`), which can sit at the bundle's default.

    Raises:
        ValueError: `default` is not a Go duration of whole hours, minutes and seconds.
    """
    deadlines = [
        int(obj.spec["activeDeadlineSeconds"])
        for obj, _ in parse_documents(files.values())
        if obj.kind == "Job" and obj.spec.get("activeDeadlineSeconds") is not None
    ]
    if not deadlines:
        return default
    floor = max(deadlines) + VERIFY_DEADLINE_MARGIN_S
    match = WHOLE_DURATION.fullmatch(default)
    if not default or match is None:
        raise ValueError(f"{default!r} is not a duration of h, m and s")
    hours, minutes, secs = (int(g or 0) for g in match.groups())
    return default if hours * 3600 + minutes * 60 + secs >= floor else f"{floor}s"


def substitution(
    tags: Iterable[str],
    directories: Mapping[str, object],
    key_sets: Mapping[str, frozenset[str]],
) -> tuple[dict[str, bool], set[str]]:
    """Which Kustomizations substitute, and which tags count as substituting (D3.3b).

    Args:
        tags: The published tags.
        directories: Each rendered directory's name under `cluster/`.
        key_sets: Each directory name mapped to its placeholder key set.

    Returns:
        Each directory name in `directories` that a tag in `tags` owns, `<tag>` and each
        `<tag><suffix>` alike, mapped to whether its own key set is non-empty. That alone
        decides `postBuild` and the `cluster-vars` edge on its Kustomization (C1
        *Substitution and escaping*). Second, the tags with any of their directories
        substituting, the per-tag set the `cluster-vars` footprint rule reads.
    """
    per_directory = {
        name: bool(key_sets.get(name))
        for tag in tags
        for name in (tag, *(kind.name(tag) for kind in TAG_KINDS))
        if name in directories
    }
    substituting = {
        split_kind(name)[0]
        for name, substitutes in per_directory.items()
        if substitutes
    }
    return per_directory, substituting


def _namespaces(files: Mapping[str, str]) -> set[str]:
    """Each `metadata.namespace` a document in `files` names.

    A `kustomization.yaml` names none, since its `namespace` is a top-level field.
    """
    return {
        obj.namespace for obj, _ in parse_documents(files.values()) if obj.namespace
    }


def kustomization_edges(
    tags: Iterable[str],
    directories: Mapping[str, Mapping[str, str]],
    ordering: Ordering,
) -> dict[str, Edges]:
    """Each Kustomization the published `tags` own mapped to its generated edges (D4.2).

    Args:
        tags: The published tags.
        directories: Each rendered directory's name under `cluster/` mapped to its files.
        ordering: The dependency map and the rules it feeds.

    Returns:
        `<tag>` for each tag, and `<tag><suffix>` for each per-tag kind whose directory the
        tag renders.

    Raises:
        ValueError: An edge names neither a published tag nor a key of `ordering.deps`.
    """
    tags = sorted(set(tags))
    known = set(tags) | set(ordering.deps)
    unknown: dict[str, set[str]] = {}

    def existing(name: str, wanted: set[str]) -> set[str]:
        if wanted - known:
            unknown[name] = wanted - known
        return wanted & known

    deferring = [tag for tag in tags if DEFERRED.name(tag) in directories]
    edges = {}
    for tag in tags:
        documents = parse_documents(
            text
            for name in (tag, *(kind.name(tag) for kind in TAG_KINDS))
            for text in directories.get(name, {}).values()
        )
        wanted = set(ordering.deps.get(tag, ()))
        if any(
            str(doc.get("apiVersion")).startswith(TRAEFIK_API_GROUP)
            for _, doc in documents
        ):
            wanted.add(TRAEFIK)
        kept = existing(tag, wanted - {tag})
        if tag in ordering.applies_last:
            # No applies-last tag's deferred apply, its own included: `<tag>-deferred`
            # depends on `<tag>`, so either edge would close a cycle.
            # DECIDED: an applies-last tag waits on no other tag's `-snapshot` or `-verify`,
            # because a verify Job probes through netpol-baseline's fences, so it would run
            # before the fences it dials are applied.
            kept |= {
                DEFERRED.name(other)
                for other in deferring
                if other not in ordering.applies_last
            }
        if ordering.workload_namespace and any(
            obj.namespace == ordering.workload_namespace for obj, _ in documents
        ):
            # Every bundle renders the shared kind, so the edge always names an existing
            # Kustomization.
            kept.add(HOMELAB_NAMESPACE)
        edges[tag] = Edges(frozenset(kept))
    for tag in deferring:
        name = DEFERRED.name(tag)
        wanted = {
            ordering.namespace_roles[ns]
            for ns in _namespaces(directories[name])
            if ns in ordering.namespace_roles
        } - {tag}
        edges[name] = Edges(frozenset({tag} | existing(name, wanted)))
    for tag in tags:
        # Each predecessor copies `<tag>`'s edges before `<tag>` gains any, so neither depends on
        # itself or the other.
        before = [
            kind.name(tag)
            for kind in TAG_KINDS
            if kind.edge is Edge.BEFORE_TAG and kind.name(tag) in directories
        ]
        for name in before:
            edges[name] = edges[tag]
        if PRECHECK.name(tag) in directories:
            # A role's own checks apply before the role, so a namespace they name must exist
            # first. DECIDED: the tag itself is not subtracted, as `-deferred` subtracts it,
            # because the cycle that forms makes `bundle_files` refuse the render, where dropping
            # the edge would leave the Job failing on a fresh cluster with no namespace.
            name = PRECHECK.name(tag)
            wanted = {
                ordering.namespace_roles[ns]
                for ns in _namespaces(directories[name])
                if ns in ordering.namespace_roles
            }
            edges[name] = Edges(edges[name].kept | existing(name, wanted))
        edges[tag] = Edges(edges[tag].kept | set(before))
        if VERIFY.name(tag) in directories:
            # A tag outside the render is kept by its own name, as a tag's edge onto it is.
            name = VERIFY.name(tag)
            wanted = set(ordering.verify_after.get(tag, ())) - {tag}
            after = {
                DEFERRED.name(other) if DEFERRED.name(other) in directories else other
                for other in existing(name, wanted)
            }
            last = DEFERRED.name(tag) if DEFERRED.name(tag) in edges else tag
            edges[name] = Edges(frozenset({last} | after))
    if unknown:
        raise ValueError(
            "a dependsOn edge names no k8s tag, so no Kustomization of that name exists: "
            + "; ".join(
                f"{name} -> {', '.join(sorted(names))}"
                for name, names in sorted(unknown.items())
            )
        )
    return drop_suspended(edges, ordering.suspended)


def drop_suspended(
    edges: Mapping[str, Edges], suspended: Iterable[str]
) -> dict[str, Edges]:
    """`edges` with every edge to a Kustomization of a `suspended` tag moved to `suspended`.

    A suspended Kustomization never advances its revision, so a dependent would wait on it
    until the resume (D5.1b). A Kustomization of a suspended tag is `<tag>` or `<tag>` with a
    per-tag suffix (`split_kind`).

    Args:
        edges: Each Kustomization mapped to its generated edges.
        suspended: The tags whose role sets `flux_suspend: true`.
    """
    suspended = frozenset(suspended)

    def is_suspended(name: str) -> bool:
        return split_kind(name)[0] in suspended

    result = {}
    for name, edge in edges.items():
        gone = frozenset(n for n in edge.kept if is_suspended(n))
        result[name] = Edges(edge.kept - gone, edge.suspended | gone)
    return result


def dependency_cycle(graph: Mapping[str, Iterable[str]]) -> list[str]:
    """A cycle in `graph`, each name mapped to the names it depends on, or [] when acyclic.

    The cycle is returned as a path that starts and ends on the same name. A name `graph`
    does not map has no edges.
    """
    sorter = TopologicalSorter(
        {name: sorted(deps) for name, deps in sorted(graph.items())}
    )
    try:
        sorter.prepare()
    except CycleError as error:
        return error.args[1][::-1]
    return []
