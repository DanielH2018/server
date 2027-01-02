"""`land_wait`: wait until a promotion covers a merge commit.

`land.sh` runs it after merging M for every PR that may move the bundle. It waits until a
promotion covers M, never on one `promote` run, because GitHub may evict a queued run and a run
may promote a newer commit. Contract C6 in docs/archive/contracts.md
states the rule, and docs/deploy/landing/landing.md, *Which landings wait on promotion*, is
the operator's view.

- It waits on `homelab` and M's changed set (`changed_set.py`), taken between M's
  `digests.json` and the one on the newest published ancestor of M's first parent. A file that
  is missing or unreadable widens the set to every name. `sha-<M>` is usually not published
  yet when the wait starts, so until it is, the set is every name and the read repeats each
  poll.
- It leaves out an expected name the cluster lacks once `homelab` has settled on R and R's own
  `digests.json` does not list the name: a commit after M removed that service, so its
  Kustomization never returns. A name R lists and the cluster lacks stays pending, as does every
  absent name while R's file is missing, unreadable or malformed. A removed tag leaves
  `WaitResult.tags` too, so the gate never asks about it.
- The deploy tags of that changed set, joined with `--services`, are the PR's tags:
  `WaitResult.tags` hands them to the landing's health gate.
  `land.sh` derives no k8s tag from paths since D6.12, so the changed set alone names them.
  D3.4's `--also` went in the same PR: a `cluster-vars` change moves the footprint of every
  substituting tag, so the changed set already holds them.
- It polls every POLL_S seconds until one of five outcomes:
    settled        Every expected Kustomization is Ready, and its
                   `status.lastAppliedOriginRevision` names a commit R that is M or descends
                   from it. When the set holds `soak`, R also carries a `flux/soak` `success`
                   (D5.3b3).
    deploy-failed  DEPLOY_HOLD holds a value other than `none`. Cause `promote-held`. With
                   no `services` and `sha-<M>` not published, the wait first polls up to
                   HOLD_PUBLISH_WAIT_S for it, because only M's file says what the hold
                   keeps back. Or R carries a `flux/soak` `failure` or `error`, read before `verify` writes
                   the hold. Cause `soak-failed`. Two failures keep the wait going instead.
                   One is read once `homelab` has moved to a descendant of R: a later
                   revision superseded R's soak (D7.2), and R's own verdict comes from it.
                   The other is one the `soak` Kustomization does not confirm
                   (`kustomizations.health_check_failed`): a kustomize-controller that is
                   replaced posts `failure` as it stops, and the new one waits on the same
                   Job.
    gave-up        LAND_WAIT_TIMEOUT_S passed, or the later deadline below. Cause
                   `promote-timeout`. Or the first Kustomization read found no kubectl
                   or no readable kubeconfig, a setup fault no later poll outlasts, so
                   the wait ends at once and frees its landing slot. Cause
                   `gate-unreadable`.
    suspended      Every one of the PR's tags is `suspended` in M's `digests.json`, so Flux
                   applies nothing for them until a PR resumes them (D5.1d): the first poll
                   that reads M's file and a `none` DEPLOY_HOLD.
                   The suspend PR ends this way. Cause `promote-suspended`. Some suspended,
                   the wait settles on the rest; one M changed while suspended at both ends
                   is left to `decide`'s hold.
    unchanged      DEPLOY_HOLD holds a value, and M's changed set is `homelab` alone with no
                   `services`: the hold keeps nothing of M's back.
- While a verification of an earlier commit P is in flight, M's `decide` waits on it rather
  than promoting, for up to IN_FLIGHT_WAIT_S. So each poll that reads `prod` differing from
  `last-good` at a strict ancestor of M moves the deadline to LAND_WAIT_TIMEOUT_S past that
  poll. It stops moving IN_FLIGHT_WAIT_S after P was first read in flight, because `decide`
  gives up there too.
- Inside the weekly reboot's no-promotion window `decide` defers (D5.2b2), so each poll inside
  it moves the deadline to LAND_WAIT_TIMEOUT_S past the window's end and prints that end. The
  window is the widest any T has, VERIFY_CAP_S, since a later T than M may promote M.
  The first such poll also moves `land.sh`'s cap by the window's remaining length, up to
  `window_grace_s`, so a lander whose unit leaves room for the window waits the deferral out
  rather than giving up on a promotion nothing has failed.
- It reads the Kustomizations with the read-only `kubectl`, ancestry with
  `git merge-base --is-ancestor`, DEPLOY_HOLD with `gh variable get`, R's `flux/soak` status
  once the Kustomizations have settled, and `prod` and `last-good` from GHCR. A read that fails keeps the wait
  going and never reads as settled, except a missing kubectl or kubeconfig, which ends it
  `gave-up`. A failed `prod` read moves no deadline.

It prints a line each time what it waits on changes.

Like `promote.py`, it reaches GitHub, GHCR, the cluster and syslog only through `forge.py` and
`flux_host.py`, and starts no subprocess itself
(scripts/deploy_tools/tests/promote/test_promote_forge_boundary.py).

Run: imported only. `uv run pytest scripts/deploy_tools/tests/promote/test_promote_land_wait.py`
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


from lib.progress import OnChange
from lib.summary import grouped

from deploy_tools import forge
from deploy_tools import forge_state
from deploy_tools.chained_timeout import (
    OCI_INTERVAL_S,
    REQUEUE_DEPENDENCY_S,
    seconds,
)
from renderer.renderer_lib.bundle import FLUX_NAMESPACE, SHARED_KINDS
from lib.tag_kinds import split_kind
from deploy_tools.changed_set import (
    ROOT,
    SOAK,
    ChangedSet,
    changed_set,
    footprints,
    suspended_changed,
    suspended_tags,
)
from deploy_tools.kustomizations import (
    health_check_failed,
    is_ready,
    kustomization_graph,
    kustomization_name as _name,
    origin_commit,
)
from deploy_tools.promote_lib import reboot_window
from deploy_tools.promote_lib.verify_promotion import IN_FLIGHT_WAIT_S
from deploy_tools.flux_host import KubectlSetupError

HOLD_VARIABLE = forge_state.HOLD_VARIABLE


class WaitReadError(RuntimeError):
    """A read outside the forge failed: a git command, or a `digests.json` that is not JSON."""


# Both mean "this fact could not be read".
READ_ERRORS = (WaitReadError, forge.ForgeError)

# At most 240 GitHub calls an hour, well inside a token's 5,000.
POLL_S = 30
# The poll once only the soak's verdict is missing, so a landing reads it soon after it posts.
# A verdict that does not arrive within `SOAK_POLL_FOR_S` is waited for at the plain poll.
SOAK_POLL_S = 10
SOAK_POLL_FOR_S = 5 * 60

# The promote timeout from the chained derivation for a one-tag bundle that substitutes when a
# rotation changes `cluster-vars` too. `_TAGS_S` is the tags' share: cluster-vars 10m, one requeue
# hop, the tag's 10m, one 10m queueing round, the OCIRepository interval and the 2m
# `retryInterval`.
# `land-wait` gives up at twice it, the second half covering `promote.yml`'s `render` and `publish`;
# test_promote_land_wait_deadline.py pins it to `chained_timeout.promote_timeout`.
_TAGS_S = 10 * 60 + REQUEUE_DEPENDENCY_S + 10 * 60 + 10 * 60 + OCI_INTERVAL_S + 2 * 60
# 210 is the soak's longest wait: `IngressProbeFailedCritical` can fire for every tag and pages at
# `for: 2m`, so a soak that finds it pending waits 2m + 90s scrape-and-eval. W alone is 90s.
PROMOTE_TIMEOUT_S = _TAGS_S + 210 + 2 * 60
LAND_WAIT_TIMEOUT_S = 2 * PROMOTE_TIMEOUT_S

# DECIDED: the deadline moves while that verification is in flight, rather than
# LAND_WAIT_TIMEOUT_S rising by IN_FLIGHT_WAIT_S, because every stuck landing would then take
# hours longer to give up.

# How far back `_published_ancestor` walks M's first-parent history. `publish` pushes every
# green master commit, so the nearest published ancestor is usually M's first parent.
ANCESTOR_WALK_MAX = 50

# How long a set hold waits for `sha-<M>`, which alone says whether the hold keeps anything of
# M's back. `promote` publishes it within a few minutes of the merge commit's green CI.
HOLD_PUBLISH_WAIT_S = 10 * 60

DIGESTS_FILE = "digests.json"
HOLD_CAUSE = "promote-held"
TIMEOUT_CAUSE = "promote-timeout"
SUSPENDED_CAUSE = "promote-suspended"
# The cause the health gate records when it cannot read its store, as land's Cause names it.
UNREADABLE_CAUSE = "gate-unreadable"
SOAK_CAUSE = "soak-failed"
SOAK_CONTEXT = "flux/soak"
SOAK_FAILED_STATES = frozenset({"failure", "error"})
# `_soak_state`'s answers for a verdict that has not arrived yet.
SOAK_MISSING_STATES = frozenset({"no status", "pending"})
# Prints the services a failed soak named; the renderer labels the soak Job's pod `app: soak`.
SOAK_READ = (
    "kubectl -n flux-system get pods -l app=soak -o "
    "jsonpath='{.items[*].status.containerStatuses[0].state.terminated.message}'"
)


@dataclass(frozen=True)
class WaitReads:
    """Every fact `land_wait` reads, one callable each.

    A read raises one of READ_ERRORS when it fails. `land_wait` keeps waiting on any such
    failure, except a failed digests read of M or its ancestor, which widens the set.

    Attributes:
        hold: DEPLOY_HOLD's value, or None when the variable does not exist.
        kustomizations: every Kustomization in flux-system, as `kubectl -o json` lists them.
        is_ancestor: whether the first commit is the second or an ancestor of it, or None when
            the checkout cannot answer yet, such as for an R it has not fetched.
        digests: the parsed `digests.json` of the bundle `sha-<C>` tags, or None when that tag
            is not published.
        published_ancestor: the newest commit on C's first-parent line, C excluded, whose
            `sha-<commit>` tag is published, or None when none is within ANCESTOR_WALK_MAX.
        in_flight: the commit `prod` names while its digest differs from `last-good`'s, the
            state `decide` waits on, or None when the two agree or neither exists.
        last_good: the commit `last-good` names, the newest one `verify` passed.
        soak: the state of the newest `flux/soak` status on commit R, or None when R has
            none.
        reboot_window: `(seconds left, end)` while inside the reboot's no-promotion window.
        sleep: waits the given seconds.
        clock: monotonic seconds.
    """

    hold: Callable[[], str | None]
    kustomizations: Callable[[], list[dict]]
    is_ancestor: Callable[[str, str], bool | None]
    digests: Callable[[str], object | None]
    published_ancestor: Callable[[str], str | None]
    in_flight: Callable[[], str | None]
    last_good: Callable[[], str]
    soak: Callable[[str], str | None]
    reboot_window: Callable[[], tuple[int, datetime] | None]
    sleep: Callable[[float], None]
    clock: Callable[[], float]


class WaitVerdict(StrEnum):
    """How `land_wait` ended."""

    SETTLED = "settled"
    DEPLOY_FAILED = "deploy-failed"
    GAVE_UP = "gave-up"
    SUSPENDED = "suspended"
    UNCHANGED = "unchanged"


@dataclass(frozen=True)
class WaitResult:
    """How `land_wait` ended.

    Attributes:
        verdict: how the wait ended.
        cause: HOLD_CAUSE or SOAK_CAUSE beside `deploy-failed`, TIMEOUT_CAUSE or
            UNREADABLE_CAUSE beside `gave-up`, SUSPENDED_CAUSE beside `suspended`, "" beside
            `settled` and `unchanged`.
        detail: why, in one sentence.
        revision: R, the commit `homelab` applied, for `settled`.
        widened: why the set was every name, or "" when the digests decided it.
        suspended: the PR's tags suspended at M, which the wait left out.
        tags: the PR's tags, `services` joined with the changed set's own (`changed_tags`),
            as the last poll read them, less any the applied bundle no longer lists. Every
            flux-owned tag when the set widened.
        moved: the tags of the changed set whose own render moved, beside `settled`. A tag of
            `tags` outside it, `services` aside, joined through a `dependsOn` chain. Empty when
            the set widened, because then no digest says what moved.
        hold_sha: the SHA DEPLOY_HOLD held, beside HOLD_CAUSE; "" otherwise.
        hold_owner: `hold_owner`'s answer for that hold, beside HOLD_CAUSE; "" otherwise.
    """

    verdict: WaitVerdict
    cause: str = ""
    detail: str = ""
    revision: str = ""
    widened: str = ""
    suspended: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    moved: tuple[str, ...] = ()
    hold_sha: str = ""
    hold_owner: str = ""

    def __post_init__(self) -> None:
        # Raises ValueError on a value outside WaitVerdict, where the result is built.
        object.__setattr__(self, "verdict", WaitVerdict(self.verdict))


_NOT_A_TAG = SHARED_KINDS | {ROOT, FLUX_NAMESPACE}


def changed_tags(names: Iterable[str]) -> set[str]:
    """The deploy tags a changed set's Kustomization names belong to."""
    return {tag for name in names if (tag := split_kind(name)[0]) not in _NOT_A_TAG}


HOLD_OWN = "own"
HOLD_OTHER = "other"
HOLD_UNATTRIBUTED = "unattributed"


@dataclass(frozen=True)
class _Hold:
    """A DEPLOY_HOLD value, split and read against one landing's own services.

    Attributes:
        sha: the held SHA, the value's first word.
        rest: what follows the SHA, "" for a bare one.
        failed: the names of a `failed=` hold, empty for every other form.
        own: the failed names that belong to one of the landing's services, sorted.
    """

    sha: str
    rest: str
    failed: tuple[str, ...]
    own: tuple[str, ...]


def _read_hold(hold: str, services: list[str] | None) -> _Hold:
    sha, _, rest = hold.partition(" ")
    failed: tuple[str, ...] = ()
    if rest.startswith("failed="):
        failed = tuple(rest.removeprefix("failed=").split(","))
    own = sorted(n for n in failed if split_kind(n)[0] in (services or ()))
    return _Hold(sha, rest, failed, tuple(own))


def hold_owner(hold: str, services: list[str] | None = None) -> str:
    """Whose failure a DEPLOY_HOLD value records, for the landing that names `services`.

    Returns:
        HOLD_OWN when a failed name is one of `services`, and HOLD_OTHER when the hold names
        failures and none is. HOLD_UNATTRIBUTED when the hold names no failure or the
        landing names no service, so nothing ties the hold to this PR or clears the PR of it.
    """
    read = _read_hold(hold, services)
    if not read.failed or not services:
        return HOLD_UNATTRIBUTED
    return HOLD_OWN if read.own else HOLD_OTHER


def hold_detail(hold: str, services: list[str] | None = None) -> str:
    """What a DEPLOY_HOLD value says: the held SHA and, for a `failed=` hold, its names.

    With `services`, the landing's own tags, it also says whether any failed name is one of
    them. The held SHA is the newest commit the promotion carried, which may be another PR's:
    a promotion carries every merge since `last-good`, and one that superseded a run carries
    that run's commit too (D7). So a hold naming none of this PR's services was most likely
    caused by another merge in the same promotion.
    """
    read = _read_hold(hold, services)
    detail = f"{HOLD_VARIABLE} holds {read.sha}"
    if read.failed:
        detail += f", and these failed: {','.join(read.failed)}"
        if services:
            detail += (
                f". This PR's {', '.join(read.own)} failed"
                if read.own
                else f". None is this PR's ({', '.join(sorted(services))}), so another "
                "merge in the same promotion, or a run it superseded, most likely caused it"
            )
    elif read.rest:
        detail += f" ({read.rest})"
    return (
        f"{detail}. That SHA may contain this merge or predate it. "
        "docs/deploy/flux-deploy-plane.md, *Clearing a hold*, says who may clear it and how"
    )


class _Expected:
    """The changed set `land_wait` waits on, read again each poll until `sha-<M>` exists."""

    def __init__(self, reads: WaitReads, merge: str) -> None:
        self._reads = reads
        self._merge = merge
        # True once `sha-<M>` was found or its read failed; the reads are not repeated after.
        self.final = False
        self._new: object | None = None
        self._old: object | None = None
        self._why = f"sha-{merge} is not published yet"
        # The last R whose `digests.json` was read, and the names it lists.
        self._applied = ""
        self._listed: frozenset[str] = frozenset()

    def _read(self) -> None:
        try:
            new = self._reads.digests(self._merge)
        except READ_ERRORS as err:
            self.final, self._why = True, f"M's {DIGESTS_FILE}: {err}"
            return
        if new is None:
            return
        self.final, self._new = True, new
        try:
            ancestor = self._reads.published_ancestor(self._merge)
            if ancestor is None:
                self._why = (
                    f"no published ancestor within {ANCESTOR_WALK_MAX} commits of M's "
                    "first parent"
                )
                return
            self._old = self._reads.digests(ancestor)
            if self._old is None:
                self._why = f"sha-{ancestor} vanished"
        except READ_ERRORS as err:
            self._why = f"the ancestor's {DIGESTS_FILE}: {err}"

    def suspended(self, services: list[str]) -> list[str]:
        """The tags of `services` suspended at M, less any M changed while suspended."""
        raced = suspended_changed(self._old, self._new)
        return sorted(suspended_tags(self._new) & set(services) - set(raced))

    def removed(self, revision: str, absent: set[str]) -> tuple[set[str], str]:
        """The names of `absent` that R's bundle does not list, and a note on a failed read.

        Args:
            revision: R, the commit `homelab` settled on, or "" before it has.
            absent: the expected names the cluster does not list.
        """
        if not revision or not absent:
            return set(), ""
        if revision != self._applied:
            try:
                listed = footprints(self._reads.digests(revision))
            except READ_ERRORS as err:
                return set(), f"; {revision[:8]}'s {DIGESTS_FILE}: {err}"
            if listed is None:
                return (
                    set(),
                    f"; {revision[:8]}'s {DIGESTS_FILE} is missing or malformed",
                )
            self._applied, self._listed = revision, frozenset(listed)
        return absent - self._listed, ""

    def changes(self, items: list[dict]) -> ChangedSet:
        """The changed set against the Kustomizations `items` lists, `ROOT` excluded."""
        if not self.final:
            self._read()
        depends_on, suspended = kustomization_graph(items)
        if self._old is None:
            cs = changed_set(self._new, None, depends_on, suspended)
            return ChangedSet(cs.names, self._why)
        return changed_set(self._new, self._old, depends_on, suspended)


def _pending(
    reads: WaitReads, merge: str, items: list[dict], expected: set[str] | frozenset[str]
) -> tuple[list[tuple[str, str]], str]:
    """Each expected name not yet settled with why, and R, `homelab`'s commit, when none is."""
    by_name = {_name(item): item for item in items}
    pending: list[tuple[str, str]] = []
    revision = ""
    for name in sorted(expected):
        item = by_name.get(name)
        if item is None:
            pending.append((name, "absent"))
            continue
        commit = origin_commit(item)
        if commit is None:
            pending.append((name, "no master@sha1 origin revision"))
            continue
        if not is_ready(item):
            pending.append((name, "not Ready"))
            continue
        covered = reads.is_ancestor(merge, commit)
        if covered is None:
            pending.append((name, f"origin {commit[:8]} not fetched yet"))
            continue
        if not covered:
            pending.append((name, f"at {commit[:8]}, before this merge"))
            continue
        if name == ROOT:
            revision = commit
    return pending, revision


def _broken_before(
    reads: WaitReads, merge: str, cs: ChangedSet, unready: set[str]
) -> set[str]:
    """`unready` when each of it only depends on what M changed and `last-good` covers M.

    `verify` does not wait on a dependent that already failed on `prod`'s commit, so once it has
    passed M, such a dependent is all that can still read unready. No later poll changes that.
    The registry is asked only when nothing else is left to wait on.
    """
    if cs.widened or not unready or not unready <= cs.names - cs.direct:
        return set()
    try:
        return unready if reads.is_ancestor(merge, reads.last_good()) else set()
    except READ_ERRORS:
        return set()


def land_wait(
    reads: WaitReads,
    merge: str,
    services: list[str],
    timeout_s: int = LAND_WAIT_TIMEOUT_S,
    poll_s: int = POLL_S,
    cap_s: float | None = None,
    window_grace_s: int = 0,
    on_root_alone: Callable[[], None] = lambda: None,
    on_ready: Callable[[int, int], None] = lambda ready, total: None,
) -> WaitResult:
    """Poll until a promotion covers `merge`, DEPLOY_HOLD holds, or `timeout_s` passes.

    The first poll reads before any sleep. A hold set before the merge ends the wait there when
    M's changed set is read or `services` names a tag, and at most HOLD_PUBLISH_WAIT_S later
    otherwise.

    Args:
        reads: the facts it reads.
        merge: M, the merge commit the landing waits on.
        services: tags the landing names on its own, such as `land.sh --tags`'s. The
            changed set's tags join them (`changed_tags`).
        timeout_s: the seconds after which it gives up.
        poll_s: the seconds between polls.
        cap_s: the seconds after which it gives up whatever an in-flight verification says,
            or None for no cap. `land.sh` passes what its own deadline leaves.
        window_grace_s: the most the reboot's no-promotion window may add to `cap_s`. The
            first poll inside the window adds the window's remaining seconds, up to this.
        on_root_alone: called on each poll that reads M's changed set as `homelab` alone,
            unwidened, with no `services`, so the wait gates no tag. The wait goes on after
            the call, and ends `unchanged` on a hold.
        on_ready: called on each poll that reads the Kustomizations, with how many of
            those it waits on are settled and how many it waits on.
    """
    started = reads.clock()
    deadline = started + timeout_s
    cap_end = None if cap_s is None else started + cap_s
    window_seen = False
    # The earlier commit last read in flight, and when it was first read so.
    earlier, earlier_since = "", 0.0
    soak_fast_until: float | None = None
    expected = _Expected(reads, merge)
    widened = ""
    progress = OnChange(lambda line: print(f"  promotion wait: {line}", flush=True))
    paused, all_paused = [], False
    tags = own = sorted(set(services))
    while True:
        line = ""
        soak_only = root_alone = False
        try:
            items = reads.kustomizations()
        except KubectlSetupError as err:
            return WaitResult(
                WaitVerdict.GAVE_UP,
                UNREADABLE_CAUSE,
                f"this host cannot read the cluster, and no retry fixes that: {err}. "
                "Give the landing user a readable kubeconfig, then re-run land.sh",
                widened=widened,
                tags=tuple(tags),
            )
        except READ_ERRORS as err:
            items, line = None, f"the Kustomizations could not be read: {err}"
        if items is not None:
            cs = expected.changes(items)
            tags = sorted(set(services) | changed_tags(cs.names))
            # A widened set names every tag, so a hold's failed names are no evidence of this PR's
            # own.
            own = tags if not cs.widened else sorted(services)
            widened, paused = cs.widened, expected.suspended(tags)
            root_alone = not (cs.widened or cs.names or services)
            if root_alone:
                on_root_alone()
            # Every tag the wait covers is suspended, so nothing of M is left to wait on.
            all_paused = bool(paused) and set(paused) == set(tags)
            # `soak` reads Ready only once its Job has judged, so the wait reads R's `flux/soak`
            # verdict instead of waiting on it.
            names = {
                n for n in cs.names if split_kind(n)[0] not in paused and n != SOAK
            } | {ROOT}
            pending, revision = _pending(reads, merge, items, names)
            absent = names - {_name(item) for item in items}
            removed, unread = expected.removed(revision, absent)
            names -= removed
            pending = [(name, why) for name, why in pending if name not in removed]
            tags = [tag for tag in tags if tag not in removed]
            unready = {name for name, _ in pending}
            broken = _broken_before(reads, merge, cs, unready)
            pending = [(name, why) for name, why in pending if name not in broken]
            on_ready(len(names) - len(pending), len(names))
            waiting = grouped(pending, noun="Kustomization")
            if SOAK in cs.names:
                deadline = max(deadline, started + soak_deadline_s(items))
            if not pending and not all_paused and SOAK in cs.names:
                soak = _soak_state(reads, revision)
                soak_only = soak in SOAK_MISSING_STATES
                no_verdict = (
                    _soak_no_verdict(reads, revision)
                    if soak in SOAK_FAILED_STATES
                    else ""
                )
                if no_verdict:
                    waiting = f"{SOAK_CONTEXT} on {revision[:8]} ({soak}, {no_verdict})"
                elif soak in SOAK_FAILED_STATES:
                    return WaitResult(
                        WaitVerdict.DEPLOY_FAILED,
                        SOAK_CAUSE,
                        f"{SOAK_CONTEXT} reads {soak} on {revision[:8]}. The soak Job "
                        f"names the services it failed: `{SOAK_READ}`",
                        revision=revision,
                        widened=widened,
                        tags=tuple(tags),
                    )
                elif soak != "success":
                    waiting = f"{SOAK_CONTEXT} on {revision[:8]} ({soak})"
            if not waiting and not all_paused:
                gone = (
                    f"; its bundle no longer lists {', '.join(sorted(removed))}"
                    if removed
                    else ""
                )
                if broken:
                    gone += (
                        f"; {', '.join(sorted(broken))} was broken before this merge, and "
                        "the promotion passed without it"
                    )
                return WaitResult(
                    WaitVerdict.SETTLED,
                    detail=f"{len(names) - len(broken)} Kustomizations applied "
                    f"{revision[:8]}{gone}",
                    revision=revision,
                    widened=widened,
                    suspended=tuple(paused),
                    tags=tuple(tags),
                    moved=()
                    if cs.widened
                    else tuple(sorted(changed_tags(cs.direct - removed))),
                )
            line = f"waiting on {waiting}{unread}"
            if widened:
                line += f" (every name: {widened})"
        hold, hold_read = None, False
        try:
            hold, hold_read = forge_state.parse_hold(reads.hold()).reason, True
        except READ_ERRORS as err:
            line = f"{line}; {HOLD_VARIABLE} could not be read: {err}"
        if hold is not None and root_alone:
            return WaitResult(
                WaitVerdict.UNCHANGED,
                detail=f"{merge[:8]} changes no service, so {HOLD_VARIABLE} keeps nothing of "
                "it back",
            )
        unpublished = not (services or expected.final)
        if (
            hold is not None
            and unpublished
            and reads.clock() < started + HOLD_PUBLISH_WAIT_S
        ):
            line += (
                f"; {HOLD_VARIABLE} is set, and sha-{merge[:8]} says what it keeps back"
            )
        elif hold is not None:
            return WaitResult(
                WaitVerdict.DEPLOY_FAILED,
                HOLD_CAUSE,
                hold_detail(hold, own),
                widened=widened,
                tags=tuple(tags),
                hold_sha=hold.partition(" ")[0],
                hold_owner=hold_owner(hold, own),
            )
        # An unread hold may be the one that says `decide` refused this change to a suspended tag.
        if all_paused and hold_read:
            return WaitResult(
                WaitVerdict.SUSPENDED,
                SUSPENDED_CAUSE,
                f"{', '.join(paused)} is suspended at {merge[:8]}, so Flux applies "
                "nothing for it until a PR removes its flux_suspend",
                widened=widened,
                suspended=tuple(paused),
                tags=tuple(tags),
            )
        now = reads.clock()
        commit, note = _earlier_in_flight(reads, merge)
        if commit and commit != earlier:
            earlier, earlier_since = commit, now
        if commit and now - earlier_since < IN_FLIGHT_WAIT_S:
            deadline = max(deadline, now + timeout_s)
        left, window_note = _reboot_window(reads)
        if left is not None:
            deadline = max(deadline, now + left + timeout_s)
            # DECIDED: once per wait. A cap is hours long and windows are a week apart, so a
            # wait never meets a second one; adding on every poll would count the window again
            # each time.
            if cap_end is not None and not window_seen:
                cap_end += min(left, window_grace_s)
            window_seen = True
        line += note + window_note
        progress(line)
        if now >= deadline or (cap_end is not None and now >= cap_end):
            return WaitResult(
                WaitVerdict.GAVE_UP,
                TIMEOUT_CAUSE,
                f"no promotion covered {merge[:8]} within {int(now - started)}s. Look first "
                "at the `promote` workflow's failed `publish` jobs: a publish refusal leaves "
                "no sha-<commit> tag to promote",
                widened=widened,
                tags=tuple(tags),
            )
        if soak_only and soak_fast_until is None:
            soak_fast_until = now + SOAK_POLL_FOR_S
        fast = soak_only and soak_fast_until is not None and now < soak_fast_until
        reads.sleep(min(SOAK_POLL_S, poll_s) if fast else poll_s)


def soak_deadline_s(items: list[dict]) -> int:
    """Twice the soak's listed `timeout`, plus the interval and `retryInterval`.

    `verify` never waits longer than that sum, whichever names R changes, so this bounds a
    wait that holds no bundle to size it from. 0 when `soak` is not listed or its `timeout` is unreadable, so the constant stands.
    """
    spec = next((i.get("spec") or {} for i in items if _name(i) == SOAK), {})
    try:
        return 2 * (seconds(spec.get("timeout", "")) + OCI_INTERVAL_S + 2 * 60)
    except ValueError:
        return 0


def _soak_no_verdict(reads: WaitReads, revision: str) -> str:
    """Why a `flux/soak` failure on R is no verdict on R, or "" when it is one.

    The read is a fresh one, because the caller's Kustomizations predate the status. A read
    that fails confirms nothing, so the wait goes on: `verify` holds a failure that is real.
    """
    try:
        items = reads.kustomizations()
    except READ_ERRORS as err:
        return f"unconfirmed: the Kustomizations could not be read: {err}"
    by_name = {_name(item): item for item in items}
    commit = origin_commit(by_name.get(ROOT, {}))
    if commit and commit != revision and reads.is_ancestor(revision, commit):
        return f"superseded by {commit[:8]}"
    if not health_check_failed(by_name.get(SOAK, {})):
        return "not confirmed by the soak Kustomization"
    return ""


def _soak_state(reads: WaitReads, revision: str) -> str:
    """R's `flux/soak` state, `no status` when it has none, or why the read failed."""
    try:
        return reads.soak(revision) or "no status"
    except READ_ERRORS as err:
        return f"unreadable: {err}"


def _earlier_in_flight(reads: WaitReads, merge: str) -> tuple[str, str]:
    """The strict ancestor of `merge` whose verification is in flight, or "", and a note.

    A verification of `merge` itself, or of a commit after it, is one the base timeout already
    covers, so it moves no deadline. A read that fails moves none either; the note says so.
    """
    try:
        commit = reads.in_flight()
    except READ_ERRORS as err:
        return "", f"; prod and last-good could not be read: {err}"
    if commit is None or commit == merge or not reads.is_ancestor(commit, merge):
        return "", ""
    return commit, f"; a verification of {commit[:8]}, before this merge, is in flight"


def _reboot_window(reads: WaitReads) -> tuple[int | None, str]:
    """Seconds until the reboot's no-promotion window ends, None outside it, and a note."""
    try:
        found = reads.reboot_window()
    except (*READ_ERRORS, reboot_window.ReadError) as err:
        return None, f"; the reboot schedule could not be read: {err}"
    if found is None:
        return None, ""
    return found[
        0
    ], f"; promotions wait for the reboot window's end, {found[1]:%a %H:%M} UTC"
