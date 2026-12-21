"""Which claimed issues a still-running fan-out batch is working, read from the run manifests.

`findings.py` judges a claim by the worktree it names. A batch in this repo is claimed under
the orchestrator's worktree, which carries no commits and stays clean, so once the
orchestrator's session dies `classify` calls that worktree REMOVABLE and every claim it holds
reads stale. The batches outlive it, because each runs as its own systemd user unit, and `next`
would offer their issues to a second session until the batch opened its PR. This module
answers the question the worktree cannot: is a batch that names this issue still running?

A batch's unit runs on the host the manifest names, which may be a peer. A host that cannot be
read answers "cannot tell", and the caller holds the claim: releasing it on a failed read hands
live work to a second session, the same fail-safe direction `claim_is_live` takes for an
unreadable worktree.
"""

import subprocess
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path


from dev.fanout_lib.manifest import MANIFEST_DIR, Batch, all_runs
from dev.fanout_lib.target import SERVER
from dev.fanout_lib.transport import run_command

# Bounds a host that accepts the ssh connection and then hangs; the ssh leg's own ConnectTimeout is
# 8s.
IS_ACTIVE_TIMEOUT_S = 10.0
# Any state other than these and `inactive`/`failed` is read as "cannot tell".
_RUNNING = frozenset({"active", "activating", "reloading", "deactivating"})
_FINISHED = frozenset({"inactive", "failed"})


@dataclass(frozen=True)
class BatchHold:
    """Why a running batch keeps an issue's claim live, and the branch `launch` claimed it under.

    Attributes:
        reason: the running batch, or "cannot tell" with what failed.
        claimed_under: the branch `launch` wrote the claim with. A batch in this repo is
            claimed under the orchestrator's branch, and another repo's under its own.
    """

    reason: str
    claimed_under: str

    def reason_for(self, holder: str) -> str:
        """The reason a `claims` row prints for a claim ``holder`` holds on this issue.

        A holder other than ``claimed_under`` still keeps the hold, because the batch is
        working the issue whoever holds the claim, and releasing it would offer the issue to a
        third session. The reason says so, rather than reading as if the batch held the claim.
        """
        if holder == self.claimed_under:
            return self.reason
        return (
            f"{self.reason}, which claimed it as `{self.claimed_under}`; "
            f"this claim by `{holder}` is held only because that batch is working the issue"
        )


def _host_states(
    host: str, units: list[str], run: Callable[..., subprocess.CompletedProcess]
) -> list[str] | str:
    """Each unit's `is-active` state, in order, or the reason the host could not be read.

    One call per host covers every unit on it, because `ufw limit ssh` rejects a sixth
    connection inside 30 seconds. `is-active` prints one line per unit and exits non-zero when
    any of them is not active, so the exit code says nothing and the line count decides. An
    empty stdout is a failed read, never "every unit is inactive": the local leg without a user
    bus prints nothing to stdout and exits 1.
    """
    try:
        done = run(
            host, f"systemctl --user is-active {' '.join(units)}", IS_ACTIVE_TIMEOUT_S
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"{type(exc).__name__}: {exc}"
    if done.returncode == 255:
        return f"ssh failed: {done.stderr.strip() or 'exit 255'}"
    states = done.stdout.split()
    if len(states) != len(units):
        return (
            f"expected {len(units)} unit state(s), got {len(states)}"
            f"{': ' + done.stderr.strip() if done.stderr.strip() else ''}"
        )
    return states


# DECIDED: a server batch stays claimed under the orchestrator's branch, and this read of the run
# manifests stays (#12774). A claim under the batch's own branch would drop the read and lose this:
# - Release. `findings_lib.claim._peer_reason` holds a peer host's worktree on registration alone,
#   so an issue whose batch finished there would stay withheld until its tree is removed. A local
#   batch's lock reads live for a day. The unit's state frees the issue once the unit ends.
# - Order. `claims.claim_batch` drops a refused issue and names the batch, so its branch, from the
#   rest. A claim before the tree exists is stale at birth, and one after it splits
#   `launch.launch_command`, the one ssh call a batch spends.
# - Filing. `claim` files an issue under the milestone of the branch it claims for, which for a
#   batch's branch is none.
def running_batch_holds(
    repo: str | None,
    issues: Collection[int],
    root: Path = MANIFEST_DIR,
    run: Callable[..., subprocess.CompletedProcess] = run_command,
) -> dict[int, BatchHold]:
    """Each of ``issues`` a standing batch in ``repo`` names, mapped to why its claim is held.

    A batch is consulted only when it has no `removed_at`, works ``repo``, and names one of
    ``issues``, so a call with no stale claims reads files and runs nothing. An issue whose
    batch unit has finished is left out, and its claim stays stale.

    Args:
        repo: the register the claims are in, as `OWNER/NAME`, or None for this repo's.
        issues: the issue numbers whose claims read stale by their worktree.
        root: the manifest directory.
        run: `fanout_lib.transport.run_command`-shaped, `(host, command, timeout)`. A test
            seam, so no test reads a real unit or opens an ssh connection.

    Returns:
        `{issue: BatchHold}`. Its reason is in the words a `claims` row prints: the running
        batch, or "cannot tell" with what failed.
    """
    repo = repo or SERVER
    wanted = set(issues)
    by_host: dict[str, list[tuple[str, Batch]]] = {}
    for manifest in all_runs(root):
        for b in manifest.batches:
            if not b.removed_at and b.repo == repo and wanted & set(b.issues):
                # The branch `launch` claimed under, as `fanout_lib.claims` documents it.
                claimed_under = (
                    manifest.orchestrator_branch if b.repo == SERVER else b.branch
                )
                by_host.setdefault(b.host, []).append((claimed_under, b))
    holds: dict[int, BatchHold] = {}
    for host, entries in by_host.items():
        states = _host_states(host, [b.unit for _, b in entries], run)
        for i, (claimed_under, b) in enumerate(entries):
            if isinstance(states, str):
                reason = (
                    f"cannot tell whether fan-out batch {b.batch} on {host} is running "
                    f"({states}); held"
                )
            elif states[i] in _RUNNING:
                reason = (
                    f"fan-out batch {b.batch} is still running ({b.unit} on {host})"
                )
            elif states[i] in _FINISHED:
                continue
            else:
                reason = (
                    f"cannot tell whether fan-out batch {b.batch} on {host} is running "
                    f"(unit state `{states[i]}`); held"
                )
            for n in wanted & set(b.issues):
                holds.setdefault(n, BatchHold(reason, claimed_under))
    return holds
