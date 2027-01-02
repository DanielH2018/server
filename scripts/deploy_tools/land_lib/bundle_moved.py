"""Whether a merge changes the bundle `promote` publishes, read from two local renders.

`deploy.deploy_phase` asks before it waits on the promotion. A PR whose merge commit and first
parent render the same bundle gives Flux nothing to apply, so its landing has nothing to wait
for and nothing to gate. The render is the promotion's own: every published tag and every
image context, each side by its own commit's renderer in a snapshot from `tools.gate_snapshot`.

`runs_in_promotion` names the exception. A PR that changes the code a promotion runs waits for
one even when the bundle is the same, because PR CI cannot run `promote.yml`. A document or a
test is no such code.

Typical usage example (`deploy.py`'s, after master CI is green on the merge commit):

    if runs_in_promotion(paths) or bundle_moved(ln.opts.primary, ln.merge_sha):
        promotion.wait_on_promotion(ln)
"""

from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from deploy_tools.land_lib.host_shared import HostTree
from deploy_tools.land_lib.host_wait import RenderFailed, render_tree
from deploy_tools.land_lib.outcome import say
from deploy_tools.land_lib.tools import gate_snapshot
from lib.git import git as run_git
from lib.k8s_roles import k8s_tags_in
from lib.path_kinds import moves_the_bundle

# tests/repo/ci_workflows/test_promote_runtime_imports.py holds each file promote.yml runs to these.
PROMOTION_CODE = (
    ".github/actions/",
    ".github/workflows/promote.yml",
    "hosts/lib/builder_ci_grade.py",
    "hosts/lib/ci_verdict.py",
    "hosts/lib/github_rest.py",
    "hosts/lib/reconcile_lib/__init__.py",
    "hosts/lib/reconcile_lib/activate.py",
    "hosts/lib/reconcile_lib/common.py",
    "hosts/lib/reconcile_lib/lines.py",
    "hosts/lib/reconcile_lib/ufw.py",
    "pyproject.toml",
    "scripts/deploy_tools/",
    "scripts/lib/",
    "scripts/renderer/",
    "scripts/secrets_mgmt/",
    "uv.lock",
)
# Parts of those directories that run only on the machine that lands or that runs a runbook.
NOT_PROMOTION_CODE = (
    "scripts/deploy_tools/land_lib/",
    "scripts/deploy_tools/runbook_gates_lib/",
)
# The soak Job carries the commit it judges, so both sides render it at one fixed SHA.
REVISION = "0" * 40


def runs_in_promotion(paths: Iterable[str]) -> bool:
    """Whether a changed path may be code, a pin or a dependency that `promote.yml` runs with."""
    return any(
        path.startswith(PROMOTION_CODE)
        and not path.startswith(NOT_PROMOTION_CODE)
        and moves_the_bundle([path])
        for path in paths
    )


def render_bundle(snapshot: Path) -> HostTree | RenderFailed:
    """The bundle and image contexts `promote` would publish from `snapshot`, keyed by path."""
    try:
        tags = sorted(k8s_tags_in(snapshot))
    except (OSError, ValueError) as exc:
        say(f"the service list at {snapshot} could not be read: {exc}")
        return RenderFailed()
    roles = [arg for tag in tags for arg in ("--role", tag)]
    return render_tree(
        snapshot, ["cluster", "--revision", REVISION, "--all-images", *roles], Path()
    )


@dataclass(frozen=True)
class BundleReads:
    """Every boundary the comparison crosses, so a test replaces one field."""

    snapshot: Callable[[Path, str], AbstractContextManager[Path | None]] = gate_snapshot
    render: Callable[[Path], HostTree | RenderFailed] = render_bundle
    git: Callable[..., Any] = run_git


REAL_READS = BundleReads()


def bundle_moved(primary: Path, merge: str, reads: BundleReads = REAL_READS) -> bool:
    """Whether the bundle at `merge` differs by any byte from the one at its first parent.

    It runs the merge commit's renderer, so the caller calls it only once master CI is green
    there. A parent, snapshot or render it cannot read counts as a difference, so a failure
    waits on the promotion rather than skips it.
    """
    parent = reads.git("rev-parse", "--verify", f"{merge}^1", cwd=primary, check=False)
    if parent.returncode != 0:
        say(f"no first parent of {merge[:12]} to compare its bundle with")
        return True
    sides = []
    for sha in (merge, parent.stdout.strip()):
        with reads.snapshot(primary, sha) as tree:
            side = RenderFailed() if tree is None else reads.render(tree)
        if isinstance(side, RenderFailed) or not side:
            say(f"no bundle rendered at {sha[:12]}, so it counts as changed")
            return True
        sides.append(side)
    return sides[0] != sides[1]
