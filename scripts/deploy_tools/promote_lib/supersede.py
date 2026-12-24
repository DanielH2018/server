"""`decide` promoting T over a verification in flight: when it may, and against what (D7.5).

While `prod` and `last-good` name different digests, a run's verification is in flight, and
`decide` waits on it (`verify_promotion.wait_settled`). With `promote.SUPERSEDE` on, it may
instead promote T over P, `prod`'s commit, when every condition below holds. T's bundle
carries P's changes, so T's verification takes its changed set against `last-good` and covers
both, and P's run prints `superseded` and writes nothing (`superseded.py`, D7.1).

THE CONDITIONS. `verify_promotion.wait_settled` reads the first two and asks
`supersedable` the third; `refusal` reads the rest once T is chosen:
  - DEPLOY_HOLD reads `none`;
  - `prod` is in flight: it differs from `last-good` and is not the `held` digest;
  - `prod` is not the `superseding` digest, so P did not itself supersede a run and a
    verification is superseded at most once (`artifact_retention.SUPERSEDING_TAG`);
  - no name in P's set, P against `last-good`, reads `failure` or `error` on P's commit;
  - T's own change, T against P, shares no name with P's set but `homelab` and `soak`;
  - neither holds `longhorn`, `flux` or `cluster-vars`, each of which has its own window in
    `verify`, and neither was widened to every name;
  - no commit in (`last-good`, T] is serial (`serial.py`), unless P or T changes no tag, so
    that the one verification covers the serial commit alone;
  - T names no forward-only tag and no snapshot role against `last-good`, checked by
    `decide` on the promotion `_promotion` returns.
A condition that fails returns `decide` to the wait, which promotes T once P settles.
docs/deploy/flux-deploy-plane.md, *Verification*, is the operator's view.

Run: imported only. `uv run pytest scripts/deploy_tools/tests/promote/test_promote_supersede.py`
"""

from collections.abc import Callable

from deploy_tools.artifact_retention import SUPERSEDING_TAG
from deploy_tools.changed_set import ROOT, SOAK, ChangedSet, changed_set
from deploy_tools.promote_lib import verify_promotion as verify
from deploy_tools.promote_lib.flux_status import FAILED_STATES, flux_states
from deploy_tools.promote_lib.reads import Reads
from deploy_tools.promote_lib.serial import is_serial

# Each has its own provisional window in `verify`, which a superseding promotion does not compose.
OWN_WINDOW = frozenset({"longhorn", "flux", "cluster-vars"})
# Every changed set beside a tag holds these, so they never make two sets overlap.
ALWAYS = frozenset({ROOT, SOAK})


def supersedable(reads: Reads) -> Callable[[str], bool]:
    """Whether T may take over the run `prod`'s digest names: it is not the `superseding` one.

    `verify_promotion.wait_settled` asks it only once it has read DEPLOY_HOLD as `none` and
    `prod` in flight and not `held`, so those reads are made once a poll.
    """
    return lambda prod: reads.digest(SUPERSEDING_TAG) != prod


def _changed(new: dict[str, bytes], old: dict[str, bytes]) -> ChangedSet:
    """`new`'s changed set against `old`, with `new`'s `dependsOn` and suspended names."""
    depends_on, suspended = verify.bundle_graph(new, verify.flux_kustomizations(new))
    return changed_set(
        verify.bundle_digests(new), verify.bundle_digests(old), depends_on, suspended
    )


def refusal(
    reads: Reads,
    lower: str | None,
    prod: str | None,
    target: str,
    prod_bundle: dict[str, bytes] | None,
    last_good_bundle: dict[str, bytes] | None,
    target_bundle: dict[str, bytes] | None,
) -> str:
    """Why T may not supersede P, or "" when it may.

    Args:
        reads: the reads `decide` makes; `statuses` reads P's commit.
        lower: `last-good`'s commit.
        prod: P, `prod`'s commit.
        target: T.
        prod_bundle: P's bundle.
        last_good_bundle: `last-good`'s bundle.
        target_bundle: T's bundle.

    Raises:
        Whatever a read raises, so a failed read is `decide`'s `error`.
    """
    if (
        prod is None
        or prod_bundle is None
        or last_good_bundle is None
        or target_bundle is None
    ):
        return "decide read no commit or bundle for P, last-good or T"
    p_set = _changed(prod_bundle, last_good_bundle)
    t_own = _changed(target_bundle, prod_bundle)
    for name, found in (("P's set", p_set), ("T's own change", t_own)):
        if found.widened:
            return f"{name} widened to every name: {found.widened}"
        if own := sorted(found.names & OWN_WINDOW):
            return f"{name} holds {', '.join(own)}, which verify waits on in its own window"
    if overlap := sorted((t_own.direct & p_set.names) - ALWAYS):
        return f"T changes {', '.join(overlap)}, which P is still verifying"
    if (p_set.direct - ALWAYS and t_own.direct - ALWAYS) and (
        alone := next(
            (c for c in reads.walk(lower, target) if is_serial(reads.changed_paths(c))),
            None,
        )
    ):
        return f"{alone} deploys alone"
    states = flux_states(reads.statuses(prod))
    if failing := sorted(
        name for name in p_set.names | {ROOT} if states.get(name) in FAILED_STATES
    ):
        return f"P already reads failure for {', '.join(failing)}, so P settles first"
    return ""
