#!/usr/bin/env python3
"""Refuse a PR whose render diff Flux would apply unsafely (D4.4, D5.1d, D5.1f, D6.12).

This gate renders the cluster at the PR's base and head with `homelab-render cluster` and
refuses five shapes. It was `cross_plane_order.py` until D6.12, when every k8s role was
flux-owned and its arm 1, the order between a flux-owned and an Ansible-owned tag along one
dependency edge, lost its subject. R4.7 deleted arm 4, the retirement arm, with the play's
teardown. The numbers of the arms that stay are kept, because docs and commit messages cite
them. A tag counts for arm 2 whenever its
`cluster/<tag>/` or `cluster/<tag>-deferred/` output moves, an image bump included.

- **Arm 2, edge first.** A tag that is a k8s entry at both ends gains a `dependsOn` edge, and
  its own render moves in the same PR. A tag the PR adds is not judged: its Kustomization is
  born with its edges.
- **Arm 3, a dropped object (D5.1f, D6.19).** A tag that is a k8s entry at the base loses an object of
  any kind from its render, or leaves the render whole, and no commit in `base..head` carries `Removes-Object:
  <kind>/<namespace>/<name>` for it (`lib/removes_object.py`), compared with the trailing
  `-<digest8>` removed from both names. Flux would prune it while its
  Kustomization reads Ready. A rename passes: the object's kind, namespace and name, with the
  renderer's trailing `-<digest8>` removed, still render in the head. So does an object
  labelled or annotated `kustomize.toolkit.fluxcd.io/prune: disabled`, which prune never
  deletes. `decide` judges the same drop (`object_loss.py`).
- **Arm 5, a suspended tag's render (D5.1d).** A tag that `digests.json` marks `suspended` at
  both ends has a different `own` digest, its `cluster/<tag>/` output alone. A suspended tag
  applies nothing until its resume, so the change would sit merged and unapplied. The same
  change passes in the PR that resumes the tag, since the tag is then not suspended at the head.
  The arm reads the `suspended` field, never the `flux_suspend` key, so a role that derives
  the key from another variable is covered too. A shared-template change whose render reaches the tag waits for the resume.
- **Arm 6, the tag rule (D6.19).** A tag in the base render leaves the head while its role
  directory stays, `flux` is missing at the head, or a tag whose base render holds a
  PersistentVolume leaves at all (`tag_rule.py`). The publish job's guard is the same rule
  against `prod`, which also catches a PR whose checks ran on an old base.
- **Arm 7, a dropped account.** A workload in both renders names a ServiceAccount at the base and
  none at the head. The API server copies `serviceAccountName` into the older `serviceAccount`,
  which no manager owns, and fills the name from that copy when an apply leaves it out. So the
  live workload keeps the old account, and creates no pod once that account is pruned. Naming
  `default` replaces both fields.

Arm 3 reads the trailers from the PR's own commits, and the CI step runs on pull requests
only, where `HEAD^1..HEAD` is those commits and the merge.

There is no bypass for arm 2. Two PRs that merge back to back each pass alone; `docs/deploy/landing/landing.md`
states how to split a refused PR.

Exit codes: 0 clean; 1 refused; 2 a render failed, so the gate could not judge.

Run: uv run python scripts/validate/render_diff_gates.py --base origin/master
     uv run pytest scripts/validate/tests/renders/test_validate_render_diff_gates.py
"""

import hashlib
import json
import subprocess
import sys
import tempfile
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from deploy_tools.changed_set import suspended_changed
from deploy_tools.object_loss import bundle_documents, prune_disabled, stem
from deploy_tools import tag_rule
from deploy_tools.promote_lib.prune import ReadError
from lib import removes_object, yaml_fast
from lib.cli_help import ArgumentParser
from renderer.renderer_lib.targets import render_targets
from lib.git import extract, git_env, git_stdout
from lib.json_types import as_object
from lib.k8s_objects import K8sObject
from lib.k8s_roles import role_dirs
from lib.render_guard import k8s_services
from lib.repo_paths import REPO
from lib.tag_kinds import DEFERRED, split_kind
from renderer.renderer_lib.bundle import DIGESTS, SHARED_KINDS
from renderer.renderer_lib.cluster import NAMESPACE_ROLE_VARS
from renderer.renderer_lib.ordering import (
    Ordering,
    kustomization_edges,
)
from renderer.renderer_lib.pod_names import any_pod_template

from renderer.template_filters.toposort import K8S_APPLIES_LAST, build_k8s_dep_map
from validate.validate_lib.scratch import SCRATCH_ROOT

CLEAN, REFUSED, UNJUDGED = 0, 1, 2
SERVICES = Path("k8s/services.yml")
ROLES_DIR = Path("k8s/roles")
# The namespace keys.
CLUSTER_VARS = Path("k8s/vars.yml")


class RenderFailed(RuntimeError):
    """`homelab-render cluster` exited non-zero, so the gate has nothing to judge."""


@dataclass(frozen=True)
class Snapshot:
    """What the gate reads from one side of a PR.

    Attributes:
        renders: Each tag mapped to a digest of its `cluster/<tag>/` and
            `cluster/<tag>-deferred/` output. A tag the render left out is absent.
        deps: Each k8s entry mapped to its `build_k8s_dep_map` edges. Its keys are every
            tag Flux applies on that side.
        deferred: Each `<tag>-deferred` directory mapped to its files, for the namespace
            edges `kustomization_edges` derives.
        namespace_roles: Each namespace a role creates mapped to that role.
        objects: Each rendered directory's tag mapped to its objects, as
            `<kind>/<namespace>/<name>`; a per-tag kind's directory counts for `<tag>`.
        unpruned: The objects labelled or annotated `kustomize.toolkit.fluxcd.io/prune:
            disabled`.
        digests: The render's parsed `digests.json`, or empty when the render wrote none.
        tags: The deploy tags the render's `flux/` publishes.
        role_names: The role directories in the tree.
        accounts: Each workload whose pod template names a ServiceAccount, as
            `<kind>/<namespace>/<name>`, mapped to that account.
    """

    renders: Mapping[str, str]
    deps: Mapping[str, Iterable[str]]
    deferred: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    namespace_roles: Mapping[str, str] = field(default_factory=dict)
    objects: Mapping[str, Iterable[str]] = field(default_factory=dict)
    unpruned: Iterable[str] = ()
    digests: Mapping[str, Mapping[str, object]] = field(default_factory=dict)
    tags: Collection[str] = ()
    role_names: Collection[str] = ()
    accounts: Mapping[str, str] = field(default_factory=dict)

    def depends_on(self, tag: str) -> frozenset[str]:
        """The `dependsOn` names the renderer writes for `tag` and its deferred apply."""
        ordering = Ordering(
            deps=self.deps,
            applies_last=frozenset(K8S_APPLIES_LAST),
            namespace_roles=self.namespace_roles,
        )
        directories = {name: {} for name in self.renders} | dict(self.deferred)
        edges = kustomization_edges(self.deps, directories, ordering)
        return frozenset().union(
            *(edges[n].kept for n in (tag, DEFERRED.name(tag)) if n in edges)
        )


def counted(base: Snapshot, head: Snapshot) -> set[str]:
    """The tags whose render moves between the two sides, a tag added or dropped included."""
    return {
        tag
        for tag in base.renders.keys() | head.renders.keys()
        if base.renders.get(tag) != head.renders.get(tag)
    }


def problems(base: Snapshot, head: Snapshot) -> list[str]:
    """Arm 2's reasons the PR must be split, one line each; empty when it may land as one."""
    found = []
    for tag in sorted(counted(base, head)):
        if tag not in base.deps or tag not in head.deps:
            continue
        gained = head.depends_on(tag) - base.depends_on(tag)
        if gained:
            found.append(
                f"arm 2: {tag} gains dependsOn {sorted(gained)} and its own render moves "
                f"in the same PR. Land the edge alone first, then the change."
            )
    return found


def removal_problems(
    base: Snapshot, head: Snapshot, declared: Iterable[str]
) -> list[str]:
    """Arms 3 and 4: what the PR deletes from the cluster without saying so, one line each.

    Args:
        declared: The objects a `Removes-Object` line in the PR's commits declares.
    """
    unpruned = set(base.unpruned)
    held = set().union(*(set(idents) for idents in head.objects.values()))
    accounted = {stem(ident) for ident in held.union(declared)}
    found = []
    for tag in sorted(base.deps):
        for ident in sorted(set(base.objects.get(tag, ())) - held):
            if ident in unpruned or stem(ident) in accounted:
                continue
            found.append(
                f"arm 3: {tag} no longer renders {ident}, so Flux prunes it while its "
                f"Kustomization reads Ready. If the removal is meant, add the line "
                f"`Removes-Object: {ident}` to one of the PR's commits "
                f"(docs/deploy/flux-deploy-plane.md, *Removing an object on purpose*)."
            )
    return found


def suspended_problems(base: Snapshot, head: Snapshot) -> list[str]:
    """Arm 5: each tag suspended at both ends whose own render the PR changes, one line each."""
    return [
        f"arm 5: {tag} is suspended (flux_suspend) at the base and at the head, and this PR "
        f"changes its render. A suspended tag applies nothing until its resume, so the change "
        f"would sit merged and unapplied. Land it in the PR that resumes {tag}, or after it "
        f"(docs/deploy/flux-deploy-plane.md, *Stopping one service: `flux_suspend`*)."
        for tag in suspended_changed(base.digests, head.digests)
    ]


def tag_problems(base: Snapshot, head: Snapshot) -> list[str]:
    """Arm 6: each tag that may not leave the render, with the base as the reference."""
    holders = tag_rule.persistent_volume_tags(
        (ident, tag) for tag, idents in base.objects.items() for ident in idents
    )
    found = tag_rule.refusals(base.tags, head.tags, head.role_names, holders)
    return [f"arm 6: {line}" for line in found]


def account_problems(base: Snapshot, head: Snapshot) -> list[str]:
    """Arm 7: each workload that stays and stops naming its ServiceAccount, one line each."""
    held = set().union(*(set(idents) for idents in head.objects.values()))
    return [
        f"arm 7: {ident} no longer names a ServiceAccount, and the live object keeps "
        f"{account}. Write `serviceAccountName: default` on it."
        for ident, account in sorted(base.accounts.items())
        if account != "default" and ident in held and ident not in head.accounts
    ]


def _objects(
    dirs: Mapping[str, Mapping[str, str]],
) -> tuple[dict, frozenset[str], dict[str, str]]:
    """Each tag's objects, the ones prune skips and the accounts, from `cluster/`'s directories."""
    files = {
        f"cluster/{name}/{path}": text.encode()
        for name, contents in dirs.items()
        for path, text in contents.items()
    }
    objects: dict[str, set[str]] = {}
    unpruned = set()
    accounts = {}
    try:
        for ident, directory, doc in bundle_documents(files):
            objects.setdefault(split_kind(directory)[0], set()).add(ident)
            if prune_disabled(doc):
                unpruned.add(ident)
            pod = (any_pod_template(K8sObject.from_item(doc)) or {}).get("spec") or {}
            if account := pod.get("serviceAccountName"):
                accounts[ident] = account
    except ReadError as exc:
        raise RenderFailed(str(exc)) from exc
    return (
        {tag: frozenset(idents) for tag, idents in objects.items()},
        frozenset(unpruned),
        accounts,
    )


def _digest(files: Mapping[str, str]) -> str:
    h = hashlib.sha256()
    for name in sorted(files):
        h.update(name.encode() + b"\0" + files[name].encode() + b"\0")
    return h.hexdigest()


def _read_dir(path: Path) -> dict[str, str]:
    if not path.is_dir():
        return {}
    return {
        str(p.relative_to(path)): p.read_text()
        for p in sorted(path.rglob("*"))
        if p.is_file()
    }


def snapshot(
    tree: Path,
    roles: Iterable[str] = (),
    python: str = sys.executable,
    targets: Callable[[Path, Path], list[str]] = render_targets,
) -> Snapshot:
    """Render `tree` with its own renderer and read what the gate judges.

    The render runs `tree`'s `homelab_render.py` under `python`, so each side of a PR renders
    with its own code. The dependency map is this checkout's `build_k8s_dep_map` over `tree`'s
    vars files and templates.

    Every tag is passed with `--role`, so the render writes the publish bundle and its
    `digests.json`. The shared kinds' directories are left out of what
    arms 1 to 3 read, as they were before the bundle was written.

    Args:
        roles: The tags to render, or none for every render target of `tree`.
        targets: How the render targets are found when `roles` is empty, called with
            `tree`'s service list and its k8s roles directory. A test narrows
            it to keep the no-roles path without rendering every tag.

    Raises:
        RenderFailed: The render exited non-zero.
    """
    services = tree / SERVICES
    k8s = k8s_services(services)
    names = {e["name"] for e in k8s}
    roles_dir = tree / ROLES_DIR
    roles = list(roles) or targets(services, roles_dir)
    with tempfile.TemporaryDirectory(prefix="cross-plane-", dir=SCRATCH_ROOT) as out:
        # DECIDED: both sides run under the PR's interpreter, not each commit's own `uv run
        # --frozen` environment, because a second environment per run costs a sync. A dependency
        # bump that changes the render is then invisible to the gate.
        cmd = [python, str(tree / "scripts/renderer/homelab_render.py"), "cluster"]
        cmd += ["--out", out]
        cmd += [arg for r in roles for arg in ("--role", r)]
        # The all-zero SHA is soak.NORMALISED_REVISION. It goes in the environment, not a flag, so
        # an older renderer ignores it rather than refusing it.
        env = {
            **git_env(),
            "HOMELAB_RENDER_REVISION": "0" * 40,
            "PYTHONPATH": str(tree / "scripts"),
        }
        proc = subprocess.run(
            cmd, cwd=tree, capture_output=True, text=True, env=env, timeout=900
        )
        if proc.returncode:
            tail = "\n".join(proc.stderr.splitlines()[-5:])
            raise RenderFailed(
                f"homelab-render exited {proc.returncode} in {tree}:\n{tail}"
            )
        cluster = Path(out) / "cluster"
        dirs = {
            p.name: _read_dir(p)
            for p in cluster.iterdir()
            if p.is_dir() and p.name not in SHARED_KINDS
        }
        digests_file = Path(out) / DIGESTS
        try:
            digests = (
                json.loads(digests_file.read_text()) if digests_file.exists() else {}
            )
        except ValueError as exc:
            raise RenderFailed(f"{DIGESTS} is not JSON: {exc}") from exc
        tags = tag_rule.bundle_tags(
            path.relative_to(out).as_posix() for path in Path(out).rglob("*.yaml")
        )
    renders = {
        tag: _digest(
            {f"{tag}/{k}": v for k, v in dirs[tag].items()}
            | {f"deferred/{k}": v for k, v in dirs.get(DEFERRED.name(tag), {}).items()}
        )
        for tag in names
        if tag in dirs
    }
    group = as_object(
        yaml_fast.safe_load((tree / CLUSTER_VARS).read_text()), str(CLUSTER_VARS)
    )
    objects, unpruned, accounts = _objects(dirs)
    return Snapshot(
        renders=renders,
        deps=build_k8s_dep_map(k8s, str(roles_dir)),
        deferred={n: f for n, f in dirs.items() if n.endswith(DEFERRED.suffix)},
        namespace_roles={
            str(group[var]): role
            for var, role in NAMESPACE_ROLE_VARS.items()
            if var in group
        },
        objects=objects,
        unpruned=unpruned,
        digests=digests if isinstance(digests, dict) else {},
        tags=tags,
        role_names=frozenset(path.name for path in role_dirs(roles_dir)),
        accounts=accounts,
    )


# The top-level trees a render reads. `extract` skips one a commit does not hold.
RENDER_TREES = ("k8s", "estate", "secrets", "scripts", "hosts")


def render_side(sha: str, dest: Path, repo: Path = REPO) -> Snapshot:
    """`sha`'s tree unpacked under `dest` and rendered with its own renderer."""
    extract(sha, dest, RENDER_TREES, repo=repo)
    return snapshot(dest)


def gate(
    base: str,
    head: str,
    repo: Path = REPO,
    render: Callable[[str, Path, Path], Snapshot] = render_side,
) -> int:
    """Judge `base..head`, each side rendered with its own tree's code.

    Args:
        repo: The checkout `base` and `head` name commits in.
        render: Renders one side as `render(sha, dest, repo)`; `render_side` by default.
    """
    base, head = (
        git_stdout("rev-parse", "--verify", f"{r}^{{commit}}", cwd=repo)
        for r in (base, head)
    )
    with tempfile.TemporaryDirectory(
        prefix="render-diff-trees-", dir=SCRATCH_ROOT
    ) as tmp:
        snaps = []
        for name, sha in (("base", base), ("head", head)):
            try:
                snaps.append(render(sha, Path(tmp) / name, repo))
            except RenderFailed as exc:
                print(
                    f"render-diff-gates: cannot judge, the {name} render failed. {exc}",
                    file=sys.stderr,
                )
                return UNJUDGED
    messages = git_stdout("log", "--format=%B", f"{base}..{head}", cwd=repo)
    found = problems(snaps[0], snaps[1])
    found += removal_problems(snaps[0], snaps[1], removes_object.declared(messages))
    found += suspended_problems(snaps[0], snaps[1])
    found += tag_problems(snaps[0], snaps[1])
    found += account_problems(snaps[0], snaps[1])
    for line in found:
        print(f"[FAIL] {line}", file=sys.stderr)
    if not found:
        print(
            f"render-diff-gates: {base[:9]}..{head[:9]} adds no edge beside a change, "
            f"removes nothing Flux owns undeclared, changes no suspended tag, drops no "
            f"tag the tag rule keeps and leaves no workload on an account it stopped naming"
        )
    return REFUSED if found else CLEAN


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--base", required=True, help="the PR's base commit")
    parser.add_argument(
        "--head", default="HEAD", help="the PR's head commit (default HEAD)"
    )
    args = parser.parse_args(argv)
    return gate(args.base, args.head)


if __name__ == "__main__":
    sys.exit(main())
