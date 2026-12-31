"""Which commits deploy alone, and the order `decide` tries master's commits in around one.

A SERIAL commit changes a forward-only pin's role, the flux role, a secret's file or the service
list. A failure of one is hard to undo or reaches every service, so its
promotion holds no other change: `decide` promotes what merged before it, then the serial
commit, then what merged after. The landings themselves merge in any order.

A bundle carries every commit before it, so a serial commit is alone only when the commits
before it are promoted first. Two things can prevent that:
  - A commit before it has red CI. Its change then reaches the cluster with the serial commit.
  - A commit before it has no verdict or bundle yet. `decide` waits for it up to ISOLATE_WAIT_S,
    and then promotes the serial commit with it.
`decide` prints which commits a promotion carries in either case.

Once a waiting commit, or the one `prod` names, has failed a promotion, no commit deploys alone
until `prod` passes it. The failed commit's fix merged after it, so an order that tries a commit
between the two first deploys the fault again and never reaches the fix. A failed commit stays on
`prod` when a reset could lose data (`forward_only.py`).

Run: imported only. `uv run pytest scripts/deploy_tools/tests/promote/test_promote_serial.py`
"""

from collections.abc import Callable, Iterable, Sequence

from lib.cluster_pin import PINS
from lib.role_paths import VALUES_PATH, is_test_path, role_for

# The role holding each forward-only pin is named for it: `k3s_longhorn_version` in `longhorn`.
PIN_ROLES = frozenset(key.removeprefix("k3s_").removesuffix("_version") for key in PINS)
SERIAL_ROLES = PIN_ROLES | {"flux"}
# DECIDED: every edit to the service list is serial, a field change on one service included.
# Every tag promotes with the bundle the list declares, and one crashlooping new service fails
# that whole promotion and sets `DEPLOY_HOLD`.
SERIAL_PATHS = frozenset({"k8s/services.yml"})

# How long `decide` waits for the CI and the bundle of a commit merged before a serial one.
ISOLATE_WAIT_S = 10 * 60
ISOLATE_POLL_S = 30


def is_serial(paths: Iterable[str]) -> bool:
    """Whether a commit or a PR that changes `paths` deploys alone."""
    paths = list(paths)
    roles = {role_for(p) for p in paths if not is_test_path(p)}
    # Many tags take their secrets from one Kustomization, `cluster-vars`. A secret's filename
    # does not say who reads it, so each one counts.
    return bool(roles & SERIAL_ROLES) or any(
        p in SERIAL_PATHS or p.startswith(VALUES_PATH) for p in paths
    )


def groups(
    prod: str,
    newest_first: Sequence[str],
    changed_paths: Callable[[str], list[str]],
    failed: Callable[[str], bool],
) -> tuple[tuple[str, ...], ...]:
    """The unpromoted commits in the order `decide` tries them, split around the oldest serial one.

    With no serial commit, or with a commit whose promotion `failed` among them or on `prod`,
    there is one group, newest first. Otherwise there are three: the commits before the serial
    one, newest first, then the serial commit, then the commits after it, oldest first, so a
    promotion that must carry the serial commit carries the fewest others.
    """
    # DECIDED: a serial commit costs a promotion of its own, because the operator ruled that
    # nothing else shares its verdict. The one exception is a range that holds a failed commit
    # or starts from one (approved 2026-12-31), where the newest commit is the one that can carry
    # the fix.
    oldest_first = tuple(reversed(newest_first))
    for at, sha in enumerate(oldest_first):
        if is_serial(changed_paths(sha)):
            if any(failed(c) for c in (prod, *newest_first)):
                break
            return oldest_first[:at][::-1], (sha,), oldest_first[at + 1 :]
    return (tuple(newest_first),)
