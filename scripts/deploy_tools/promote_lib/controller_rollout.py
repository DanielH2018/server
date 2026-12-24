"""`verify` during a Flux hop: when the controller's own replacement makes a failure provisional.

THE CONTROLLER ROLLOUT. A promotion whose changed set includes `flux` can change
kustomize-controller's own Deployment. The old pod is replaced mid-reconcile and posts
`failure` ("health check failed") for the `flux` Kustomization and for `soak`, which was
running on it. The new pod posts `success` for `flux` about 12 seconds later and waits on the
same soak Job again. A `verify` that reads the first failure ends and holds
`failed=flux,soak`.

So while STAGE_TAG is expected, a `failure` or `error` of STAGE_TAG or of SOAK is provisional:
`verify` keeps waiting for a later status on the same name, and a `success` ends the wait as
good. With none, the failure turns final, STAGE_TAG's after GRACE_S and SOAK's at `verify`'s
timeout. GRACE_S runs from the first poll that read the failure. Flux posts no timestamp that
`verify` reads, so that poll stands in for the time it was posted, which it trails by at most
one poll.

DECIDED: `flux`'s grace is a fixed 15 minutes, not `verify`'s timeout. That timeout runs to
hours (`promotion_window.VERIFY_CAP_S`), and a real `flux` failure would hold that long. `soak`
has no grace of its own, because its `success` comes only when the Job completes, and the
Job's deadline is hours too. `chained_timeout.promote_timeout` never falls below the soak's
`timeout`, which sits above that deadline, except at the cap, so a grace read from the bundle
would end no sooner. The cost is that a real soak failure in a Flux hop holds at `verify`'s
timeout.
The names are fixed too. Notification-controller's status description carries only the event
reason, so `verify` cannot tell the replaced pod's "health check failed" from a real one, and
a name outside these two that fails during the hop stays final.

Run: imported only. `uv run pytest scripts/deploy_tools/tests/promote/test_verify_promotion_controller_rollout.py`
"""

from collections.abc import Iterable

from deploy_tools.changed_set import SOAK

STAGE_TAG = "flux"
GRACE_S = 15 * 60


class Window:
    """One `verify` wait's view of the controller rollout.

    Attributes:
        failed_at: the clock reading of the first poll that read STAGE_TAG's current failure,
            or None while it has none.
    """

    def __init__(self) -> None:
        self.failed_at: float | None = None

    def provisional(
        self, expected: Iterable[str], failed: Iterable[str], now: float
    ) -> frozenset[str]:
        """The names in `failed` whose failure is provisional at `now`, because the controller may roll.

        Empty when STAGE_TAG is not among `expected`, which makes every failure final. A
        STAGE_TAG that left `failed` forgets its reading, so a later failure starts a new
        grace.
        """
        failed = frozenset(failed)
        if STAGE_TAG not in set(expected):
            return frozenset()
        if STAGE_TAG not in failed:
            self.failed_at = None
            return failed & {SOAK}
        if self.failed_at is None:
            self.failed_at = now
        if now - self.failed_at < GRACE_S:
            return failed & {STAGE_TAG, SOAK}
        return failed & {SOAK}

    def note(self) -> str:
        """The clause `verify` appends to its status line while only these failures stand."""
        return (
            f"; provisional while kustomize-controller rolls, {STAGE_TAG} for {GRACE_S}s "
            f"after the first read and {SOAK} until this wait times out"
        )
