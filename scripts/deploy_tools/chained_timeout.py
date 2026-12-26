"""How long `promote.py verify` waits: the chained timeout (D4.3), capped at VERIFY_CAP_S.

`promote_lib/verify_promotion.py:expected_set` calls `promote_timeout` with T's bundle and its changed set,
the same set `verify` expects, so the timeout and the expected statuses cannot disagree. The
operator's view is docs/deploy/flux-deploy-plane.md, *The timeout follows the chain*. Like
`changed_set`, it is pure and reaches no forge: the caller reads the bundle.

Run: imported only. `uv run pytest scripts/deploy_tools/tests/promote/test_chained_timeout.py`
"""

import re
from collections.abc import Iterable

from deploy_tools.changed_set import ROOT, SOAK
from deploy_tools.kustomizations import kustomization_graph
from deploy_tools.promotion_window import VERIFY_CAP_S

# Values of the objects the bundle does not carry, from the `sync.yaml` k8s/roles/flux/builder.py writes;
# test_chained_timeout.py fails a drift.
OCI_INTERVAL_S = 15
ROOT_TIMEOUT_S = 5 * 60
ROOT_RETRY_S = 60
# kustomize-controller's `--requeue-dependency`: each `dependsOn` hop costs up to one interval.
# test_chained_timeout.py fails a drift from the flag the flux role renders.
REQUEUE_DEPENDENCY_S = 10
# Workers kustomize-controller reconciles at once; a changed set larger than this queues in rounds.
# tests/k8s/workloads/test_flux_role.py fails a drift from `k8s_rollout_batch_width` plus one.
CONCURRENT = 5

_DURATION = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?")


def seconds(duration: str) -> int:
    """A Go duration of whole hours, minutes and seconds, such as `10m` or `1h30m`, in seconds.

    Raises:
        ValueError: any other form, or an empty one.
    """
    match = _DURATION.fullmatch(duration) if isinstance(duration, str) else None
    if match is None or not duration:
        raise ValueError(f"{duration!r} is not a duration of h, m and s")
    hours, minutes, secs = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + secs


def queueing_s(timeouts: list[int], concurrent: int) -> int:
    """An upper bound on when the last of `timeouts` finishes on `concurrent` workers.

    kustomize-controller's workers take the next queued Kustomization as one finishes, which is
    greedy list scheduling. Two bounds hold for it, and this returns the smaller:

    - rounds: `timeouts` in rounds of `concurrent`, each priced at the largest timeout. It is
      the smaller for a uniform bundle.
    - Graham's: the last job to finish, of length p, starts once every worker is busy no
      later than (sum - p) / concurrent, and so ends by (sum - max) / concurrent + max. It is
      the smaller when one long timeout sits among short ones, which rounds would price
      into every round.

    `promote_timeout` adds this to the longest `dependsOn` path, and the sum stays a bound
    under precedence: the path is at least the critical path L, and Graham's bound for
    precedence-constrained jobs is sum / concurrent + (1 - 1 / concurrent) * L.
    """
    if not timeouts:
        return 0
    longest = max(timeouts)
    rounds = -(-len(timeouts) // concurrent) * longest
    graham = -(-(sum(timeouts) - longest) // concurrent) + longest
    return min(rounds, graham)


def largest_retry_s(docs: list[dict]) -> int:
    """The largest `retryInterval` among `docs` and the root `homelab`, in seconds.

    A Kustomization whose apply failed tries again after its own `retryInterval`, so this is
    how long the slowest of them takes to retry. `promote_timeout` counts it once, and
    `verify_promotion.expected_set` derives the storage grace from it.

    Raises:
        ValueError: a `retryInterval` this module cannot read.
    """
    retries = [ROOT_RETRY_S]
    for doc in docs:
        spec = doc.get("spec")
        retry = spec.get("retryInterval") if isinstance(spec, dict) else None
        if retry is not None:
            retries.append(seconds(retry))
    return max(retries)


def promote_timeout(
    docs: list[dict],
    changed: Iterable[str] | None = None,
    concurrent: int = CONCURRENT,
    requeue_s: int = REQUEUE_DEPENDENCY_S,
    cap_s: int = VERIFY_CAP_S,
) -> int:
    """How long `verify` waits, in seconds: the chained timeout (D4.3), capped at VERIFY_CAP_S.

    With edges, a Kustomization starts only after its dependencies finish, so the wait is:

    - the longest `dependsOn` path that ends at a changed name. A changed name on it counts
      its own `timeout`. An unchanged ancestor counts none, because its apply changes nothing
      and a healthy one passes its health check at once. Each edge counts one `requeue_s`;
    - a queueing term, since each changed name waiting on health holds a worker. It is the
      smaller of two bounds on when the last one finishes: the changed names divided by
      `concurrent`, rounded up, times the largest `timeout` among them; and Graham's bound
      for greedy list scheduling, the other `timeout`s' sum divided by `concurrent`,
      rounded up, plus the largest (`queueing_s`);
    - the OCIRepository interval and the largest `retryInterval`.

    `soak` carries no edges and holds a worker of its own from the start of the rollout,
    waiting at run time for the rest, so it takes no place in the queue. When it is changed the
    wait adds what the Job needs once the changed names are Ready (`_judging_s`). Its whole
    `timeout` is not a term: the render sizes that for every Kustomization in the bundle,
    whichever ones T changes.

    The root `homelab` is always expected and is not in the bundle, so its `timeout` is the
    floor of the first two terms together, and its `retryInterval` the floor of the last. A
    Kustomization with no `timeout` times out after its `interval`, as Flux does.

    Args:
        docs: every Kustomization in T's bundle.
        changed: T's changed set, the names `verify` expects less the root. None counts every
            Kustomization in `docs` as changed.
        concurrent: kustomize-controller's `--concurrent`.
        requeue_s: kustomize-controller's `--requeue-dependency`, in seconds.
        cap_s: the ceiling, VERIFY_CAP_S. A caller that measures the chain the cap hides
            passes a larger one.

    Raises:
        ValueError: a duration this module cannot read, a `dependsOn` naming a Kustomization
            the bundle does not hold, which Flux would wait on forever, or a cycle.
    """

    def spec_of(doc: dict) -> dict:
        spec = doc.get("spec")
        return spec if isinstance(spec, dict) else {}

    def timeout_of(spec: dict) -> int:
        timeout = spec.get("timeout", spec.get("interval"))
        return 0 if timeout is None else seconds(timeout)

    timeouts = {
        (doc.get("metadata") or {}).get("name"): timeout_of(spec_of(doc))
        for doc in docs
    }
    depends_on, _ = kustomization_graph(docs)
    moved = set(timeouts) if changed is None else set(changed) - {ROOT}
    for name, deps in depends_on.items():
        missing = sorted(set(deps) - set(depends_on))
        if missing:
            raise ValueError(
                f"{name} depends on {', '.join(missing)}, which the bundle does not hold"
            )

    longest: dict[str, int] = {}

    def path_to(name: str, seen: tuple[str, ...]) -> int:
        """The longest weighted `dependsOn` path that ends at `name`, `name` included."""
        if name in seen:
            raise ValueError(f"the dependsOn edges form a cycle through {name}")
        if name not in longest:
            own = timeouts.get(name, 0) if name in moved else 0
            longest[name] = own + max(
                (requeue_s + path_to(dep, (*seen, name)) for dep in depends_on[name]),
                default=0,
            )
        return longest[name]

    chain = max(
        (path_to(name, ()) for name in moved - {SOAK} if name in depends_on),
        default=0,
    )
    waiting = [timeouts[name] for name in moved - {SOAK} if name in timeouts]
    queueing = queueing_s(waiting, concurrent)
    judging = _judging_s(docs, timeouts[SOAK]) if SOAK in moved & set(timeouts) else 0
    total = (
        max(chain + queueing, ROOT_TIMEOUT_S)
        + OCI_INTERVAL_S
        + largest_retry_s(docs)
        + judging
    )
    return min(total, cap_s)


def _judging_s(docs: list[dict], soak_timeout: int) -> int:
    """The part of `soak`'s `timeout` that is not its wait for other Kustomizations.

    `scripts/renderer/renderer_lib/soak.py:soak_files` renders that `timeout` as this module's
    figure for every other Kustomization in the bundle, plus the longest soak wait and two
    margins. This takes the first term off again, with the arguments the render passes.
    """
    others = [d for d in docs if (d.get("metadata") or {}).get("name") != SOAK]
    return max(0, soak_timeout - promote_timeout(others))
