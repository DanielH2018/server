"""The live reads `wait.py:land_wait` makes, against the forge, the host and the checkout.

`land_wait` takes a `wait.WaitReads`, so a test replaces one field and the wait never learns
where a fact came from. `live_wait_reads` builds the one the CLI runs. Each read raises
`wait.WaitReadError` or `forge.ForgeError` when it fails, and `wait.py`'s docstring states what
`land_wait` does with each.
"""

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path


from lib.git import git
from lib.repo_paths import REPO

from deploy_tools import forge
from deploy_tools import forge_state
from deploy_tools.artifact_retention import LAST_GOOD_TAG, PROD_TAG
from deploy_tools import promotion_window
from deploy_tools.promote_lib import reboot_window
from deploy_tools.promote_lib.prune import ReadError
from deploy_tools.promote_lib.reads import last_good_commit
from deploy_tools.promote_lib.wait import (
    ANCESTOR_WALK_MAX,
    DIGESTS_FILE,
    HOLD_VARIABLE,
    SOAK_CONTEXT,
    WaitReadError,
    WaitReads,
)
from deploy_tools.flux_host import FluxHost


def _wait_is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool | None:
    """`git merge-base --is-ancestor`, fetching origin and answering None on any other exit."""
    proc = git(
        "merge-base", "--is-ancestor", ancestor, descendant, cwd=repo, check=False
    )
    if proc.returncode in (0, 1):
        return proc.returncode == 0
    # 128 is most often an R this checkout has not fetched yet.
    git("fetch", "-q", "origin", cwd=repo, check=False)
    return None


def _bundle_digests(f: forge.Forge, sha: str) -> object | None:
    """The parsed `digests.json` of `sha-<sha>`, or None when that tag is not published."""
    files = f.registry.bundle(f"sha-{sha}")
    if files is None:
        return None
    raw = files.get(DIGESTS_FILE)
    if raw is None:
        raise WaitReadError(f"sha-{sha} holds no {DIGESTS_FILE}")
    try:
        return json.loads(raw)
    except ValueError as err:
        raise WaitReadError(f"sha-{sha}'s {DIGESTS_FILE} is not JSON") from err


def _in_flight(f: forge.Forge) -> str | None:
    """The commit `prod` names while it and `last-good` name different digests, else None.

    `decide` reads the same two digests (`verify_promotion.wait_settled`), so this is in flight
    exactly when `decide` would wait.
    """
    tagged = f.registry.tagged(PROD_TAG)
    last_good = f.registry.digest(LAST_GOOD_TAG)
    forge.require_first_run(
        None if tagged is None else tagged[1], last_good, f.registry.not_found
    )
    if tagged is None or last_good is None or tagged[1] == last_good:
        return None
    try:
        return forge_state.commit_of(tagged[0].get("annotations"))
    except ValueError as err:
        raise WaitReadError(f"{PROD_TAG}'s manifest has {err}") from err


def _last_good(f: forge.Forge) -> str:
    try:
        return last_good_commit(f.registry)
    except ReadError as err:
        raise WaitReadError(str(err)) from err


def _soak_status(f: forge.Forge, sha: str) -> str | None:
    found = f.github.status(sha, SOAK_CONTEXT)
    return None if found is None else found[0]


def _published_ancestor(f: forge.Forge, repo: Path, sha: str) -> str | None:
    args = ("rev-list", "--first-parent", f"--max-count={ANCESTOR_WALK_MAX}", f"{sha}^")
    proc = git(*args, cwd=repo, check=False)
    if proc.returncode != 0:
        raise WaitReadError(
            f"git {' '.join(args)} exited {proc.returncode}: {proc.stderr.strip()}"
        )
    for candidate in proc.stdout.split():
        if f.registry.digest(f"sha-{candidate}") is not None:
            return candidate
    return None


def live_wait_reads(
    f: forge.Forge,
    repo: Path,
    host: FluxHost | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> WaitReads:
    """The reads `land_wait` makes, against the forge, the host and the checkouts.

    `repo` answers the git reads. The reboot schedule comes from this module's own checkout,
    which `classify.refuse_stale_code` holds level with master during a landing, because
    `repo` may be a primary checkout that its host does not sync and that sits far behind
    master. `now` is the wall clock the reboot window is read against.
    """
    host = host or FluxHost()
    return WaitReads(
        hold=lambda: f.github.variable(HOLD_VARIABLE),
        kustomizations=host.kustomizations,
        is_ancestor=lambda a, b: _wait_is_ancestor(repo, a, b),
        digests=lambda sha: _bundle_digests(f, sha),
        published_ancestor=lambda sha: _published_ancestor(f, repo, sha),
        in_flight=lambda: _in_flight(f),
        last_good=lambda: _last_good(f),
        soak=lambda sha: _soak_status(f, sha),
        reboot_window=lambda: promotion_window.remaining(
            reboot_window.read_schedule(REPO), promotion_window.VERIFY_CAP_S, now()
        ),
        sleep=time.sleep,
        clock=time.monotonic,
    )
