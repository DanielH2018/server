#!/usr/bin/env python3
"""Refuse a PR whose render diff Flux would apply unsafely (D4.4, D5.1d, D5.1f, D6.12).

This gate renders the cluster at the PR's base and head with `homelab-render cluster` and
refuses five shapes. It was `cross_plane_order.py` until D6.12, when every k8s role was
flux-owned and its arm 1, the order between a flux-owned and an Ansible-owned tag along one
dependency edge, lost its subject. R4.7 deleted arm 4, the retirement arm, with the play's
teardown. The numbers of the arms that stay are kept, because docs and commit messages cite
them. A tag counts for arm 2 whenever its
`cluster/<tag>/` or `cluster/<tag>-deferred/` output moves, an image bump included.

- **Arm 2, edge first.** A tag that is a k8s entry at both ends gains a `dependsOn` edge onto
  another tag, and its own render moves in the same PR. Each side's edges are the ones its
  rendered `flux/<tag>.yaml` names. An edge onto a shared kind or a per-tag kind such as
  `<tag>-snapshot` does not count, because the change that needs it adds it. A tag the PR adds
  is not judged: its Kustomization is born with its edges. Nor does the edge a
  `K8S_APPLIES_LAST` tag gains onto that added tag count: a permission for a pod that does not
  exist yet admits nothing, so its order does not matter.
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

After the verdict the gate prints what the two renders differ in, which changes no exit
code: a count line, then at most `DIFF_LINES` lines of `diff_trees`, or every line with
`--full-diff`. The digests of other rendered text are left out, because each moves with the
text it hashes. Without dyff on PATH, one line says that nothing was compared.

Exit codes: 0 clean; 1 refused; 2 a render failed, so the gate could not judge.

Run: uv run python scripts/validate/render_diff_gates.py --base origin/master
     uv run pytest scripts/validate/tests/renders/test_validate_render_diff_gates.py
"""

import hashlib
import json
import re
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
from lib import removes_object
from lib.cli_help import ArgumentParser
from renderer.renderer_lib.targets import render_targets
from lib.git import extract, git_env, git_stdout
from lib.k8s_objects import K8sObject
from lib.k8s_roles import role_dirs
from lib.render_guard import k8s_services
from lib.repo_paths import REPO
from lib.tag_kinds import DEFERRED, split_kind
from renderer.renderer_lib.bundle import DIGESTS, FLUX_DIR, SHARED_KINDS
from renderer.renderer_lib.documents import parse_documents
from renderer.renderer_lib.ordering import K8S_APPLIES_LAST, SUSPENDED_DEPS
from renderer.renderer_lib.pod_names import any_pod_template
from renderer.renderer_lib.tree_diff import diff_trees
from validate.validate_lib.scratch import SCRATCH_ROOT

CLEAN, REFUSED, UNJUDGED = 0, 1, 2
SERVICES = Path("k8s/services.yml")
ROLES_DIR = Path("k8s/roles")
# The bundle's directory beside a side's tree, under the directory `render_side` is given.
OUT = "out"

DIFF_LINES = 60
DIFF_WIDTH = 160
_DIGEST_ANNOTATION = re.compile(
    r"(?m)^(\s*homelab/(?:content-digest|role-digest8): )\S+$"
)
_RERUN_VALUE = re.compile(r"(?m)^(\s*(?:- )?name: \S*DIGEST8\n\s*value: )\S+$")
_NAME = re.compile(r"(?m)^\s*(?:- )?name: \S+$")


class RenderFailed(RuntimeError):
    """`homelab-render cluster` exited non-zero, so the gate has nothing to judge."""


@dataclass(frozen=True)
class Snapshot:
    """What the gate reads from one side of a PR.

    Attributes:
        renders: Each tag mapped to a digest of its `cluster/<tag>/` and
            `cluster/<tag>-deferred/` output. A tag the render left out is absent.
        deps: Each k8s entry mapped to the names its rendered Kustomizations depend on
            (`_depends_on`). Its keys are every tag Flux applies on that side.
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
    deps: Mapping[str, Collection[str]]
    objects: Mapping[str, Iterable[str]] = field(default_factory=dict)
    unpruned: Iterable[str] = ()
    digests: Mapping[str, Mapping[str, object]] = field(default_factory=dict)
    tags: Collection[str] = ()
    role_names: Collection[str] = ()
    accounts: Mapping[str, str] = field(default_factory=dict)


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
    added = head.deps.keys() - base.deps.keys()
    for tag in sorted(counted(base, head)):
        if tag not in base.deps or tag not in head.deps:
            continue
        gained = set(head.deps[tag]) - set(base.deps[tag]) - {tag}
        gained &= head.deps.keys()
        if tag in K8S_APPLIES_LAST:
            gained -= added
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


def _depends_on(tag: str, flux_file: Path) -> frozenset[str]:
    """The names `<tag>` and `<tag>-deferred` depend on in the tag's rendered `flux_file`.

    An edge onto a suspended tag counts, from the annotation the renderer moves it to, so the
    PR that resumes a tag adds no edge to its dependents. Empty for a tag the render left out.
    """
    if not flux_file.is_file():
        return frozenset()
    found: set[str] = set()
    for obj, _ in parse_documents([flux_file.read_text()]):
        if obj.name in (tag, DEFERRED.name(tag)):
            found.update(dep["name"] for dep in obj.spec.get("dependsOn", ()))
            found.update(
                filter(None, obj.annotations.get(SUSPENDED_DEPS, "").split(","))
            )
    return frozenset(found)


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
    out: Path,
    roles: Iterable[str] = (),
    python: str = sys.executable,
    targets: Callable[[Path, Path], list[str]] = render_targets,
) -> Snapshot:
    """Render `tree` with its own renderer and read what the gate judges.

    The render runs `tree`'s `homelab_render.py` under `python`, so each side of a PR renders
    with its own code and names the edges that code writes.

    Every tag is passed with `--role`, so the render writes the publish bundle and its
    `digests.json`. The shared kinds' directories are left out of what
    arms 1 to 3 read, as they were before the bundle was written.

    Args:
        out: The directory the render writes the bundle to.
        roles: The tags to render, or none for every render target of `tree`.
        targets: How the render targets are found when `roles` is empty, called with
            `tree`'s service list and its k8s roles directory. A test narrows
            it to keep the no-roles path without rendering every tag.

    Raises:
        RenderFailed: The render exited non-zero.
    """
    services = tree / SERVICES
    names = {e["name"] for e in k8s_services(services)}
    roles_dir = tree / ROLES_DIR
    roles = list(roles) or targets(services, roles_dir)
    # DECIDED: both sides run under the PR's interpreter, not each commit's own `uv run
    # --frozen` environment, because a second environment per run costs a sync. A dependency
    # bump that changes the render is then invisible to the gate.
    cmd = [python, str(tree / "scripts/renderer/homelab_render.py"), "cluster"]
    cmd += ["--out", str(out)]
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
    cluster = out / "cluster"
    dirs = {
        p.name: _read_dir(p)
        for p in cluster.iterdir()
        if p.is_dir() and p.name not in SHARED_KINDS
    }
    digests_file = out / DIGESTS
    try:
        digests = json.loads(digests_file.read_text()) if digests_file.exists() else {}
    except ValueError as exc:
        raise RenderFailed(f"{DIGESTS} is not JSON: {exc}") from exc
    deps = {name: _depends_on(name, out / FLUX_DIR / f"{name}.yaml") for name in names}
    tags = tag_rule.bundle_tags(
        path.relative_to(out).as_posix() for path in out.rglob("*.yaml")
    )
    renders = {
        tag: _digest(
            {f"{tag}/{k}": v for k, v in dirs[tag].items()}
            | {f"deferred/{k}": v for k, v in dirs.get(DEFERRED.name(tag), {}).items()}
        )
        for tag in names
        if tag in dirs
    }
    objects, unpruned, accounts = _objects(dirs)
    return Snapshot(
        renders=renders,
        deps=deps,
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
    """`sha`'s tree unpacked under `dest` and rendered into `dest/out` by its own renderer."""
    extract(sha, dest / "tree", RENDER_TREES, repo=repo)
    return snapshot(dest / "tree", dest / OUT)


def _drop_digests(out: Path) -> None:
    """Rewrite each file under `out` without the digests of other rendered text.

    Those are the digest annotations, and the name suffix and environment value that rerun a Job
    when the text they hash moves.
    """
    for path in out.rglob("*.yaml"):
        text = path.read_text()
        text = _DIGEST_ANNOTATION.sub(r"\1digest", text)
        text = _RERUN_VALUE.sub(r"\1digest", text)
        path.write_text(_NAME.sub(lambda line: stem(line[0]), text))


def difference(
    base: Path, head: Path, full: bool = False, dyff: str = "dyff"
) -> list[str]:
    """What two rendered bundles differ in: a count line, then the lines of `diff_trees`.

    Args:
        base: The base's bundle. This call rewrites both bundles, without their digests.
        head: The head's bundle.
        full: Whether to return every line at its whole width.
        dyff: The dyff binary; a test passes one that does not exist.
    """
    _drop_digests(base)
    _drop_digests(head)
    try:
        found = diff_trees(base, head, dyff)
    except OSError as exc:
        return [f"render-diff-gates: the renders were not compared: {exc}"]
    lines = found.lines + [f"not compared: {error}" for error in found.errors]
    shown = lines if full else [line[:DIFF_WIDTH] for line in lines[:DIFF_LINES]]
    count = (
        f"render-diff-gates: {len(found.changed)} rendered files differ, "
        f"in {len(lines)} lines"
    )
    if shown != lines:
        count += (
            f", cut to {len(shown)} of {DIFF_WIDTH} columns; --full-diff prints all"
        )
    return [count, *shown]


def gate(
    base: str,
    head: str,
    repo: Path = REPO,
    render: Callable[[str, Path, Path], Snapshot] = render_side,
    full_diff: bool = False,
) -> int:
    """Judge `base..head`, each side rendered with its own tree's code.

    Args:
        repo: The checkout `base` and `head` name commits in.
        render: Renders one side as `render(sha, dest, repo)`; `render_side` by default.
        full_diff: Whether to print every line the renders differ in.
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
        differs = difference(
            Path(tmp) / "base" / OUT, Path(tmp) / "head" / OUT, full_diff
        )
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
    print("\n".join(differs))
    return REFUSED if found else CLEAN


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--base", required=True, help="the PR's base commit")
    parser.add_argument(
        "--head", default="HEAD", help="the PR's head commit (default HEAD)"
    )
    parser.add_argument(
        "--full-diff",
        action="store_true",
        help=f"print every line the two renders differ in, not the first {DIFF_LINES}",
    )
    args = parser.parse_args(argv)
    return gate(args.base, args.head, full_diff=args.full_diff)


if __name__ == "__main__":
    sys.exit(main())
