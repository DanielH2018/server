"""`promote.py verify T` and the rest of contract C2's *Verification*.

After the `tag` job moves `prod` to T, the `verify` job waits on the commit statuses that
notification-controller posts on T, one per Kustomization with the context `flux/<name>`, and
prints `good` or `failed`. The `settle` job applies that verdict: a good one moves `last-good`
to `sha-<T>`, and a failed one writes `<T> failed=<names>` to DEPLOY_HOLD, then resets `prod`
to `last-good`. When `decide` named forward-only tags T changes (its `no_reset` output), a
failed one writes T's SHA alone in place of that value, tags T's digest `held` and leaves
`prod` on T (H1.1b, `forward_only.py`).
docs/deploy/flux-deploy-plane.md, *Verification*, is the operator's view.

WHAT `verify` EXPECTS. `flux/homelab` plus `flux/<name>` for every name in T's changed set,
which `changed_set.changed_set` computes from T's `digests.json` and `prod`'s, as it does for
`land-wait`. Nothing here derives the set a second time. The Kustomizations and their
`dependsOn` and `suspend` come from T's own bundle, never from the job's `out/`, which is the
render of the commit that triggered the run.

A SUSPENDED TAG IS NOT EXPECTED (D5.1b): it never posts, so expecting it would time out,
hold and reset. `bundle_graph` leaves out every Kustomization of a tag T's `digests.json` marks
`suspended`, and any whose own document sets `spec.suspend: true`.

A DEPENDENT THAT WAS ALREADY FAILING (H1.1i) is excused: reported as `excused <name>` and not
expected. A dependent is a member of the changed set that joined only through its `dependsOn`
chain, its own footprint unchanged. Before `prod` moves, `decide` records the newest
`flux/<name>` status on `prod`'s commit for each name in the changed set (`prior_statuses`)
and hands the record on beside the bundles. `verify` excuses a dependent whose recorded status
is `failure`, so a node outage that fails `longhorn` on every revision does not hold a T that
changes only `cluster-base`. A name whose footprint T changed counts, and so does a dependent
whose record is `success`, `error` or absent. `verify` makes no read of `prod`'s commit itself:
the record is what the cluster showed before T, not after.

WHERE THE BUNDLES COME FROM. `decide` pulls both before `prod` moves and writes them under
`--bundle-dir`, with the record of `prod`'s statuses, so a registry error promotes nothing.
`verify` reads them back and makes no registry call (`verify_handoff.py`).

A SUPERSEDED RUN WRITES NOTHING (D7.2): `prod` naming another digest than T's ends the wait
as `superseded`, which exits 0 (`superseded.py`).

ONLY STATUSES FROM THIS PROMOTION COUNT. T may carry statuses from an earlier promotion of
the same commit, such as the `failure` that held it before an operator cleared the hold and
dispatched `promote` again. `verify` reads T's statuses from `--moved-at`, the time the `tag`
job moved `prod`, less MOVED_AT_SKEW_S, so an older status reads as no status at all.

THE VERDICT. Every expected status `success` is `good`, and `prod` naming another digest is
`superseded`. Any expected `failure` or `error` is
`failed`, naming those. At the timeout it is `failed`, naming every expected name that is not
`success`. In a Longhorn hop another name's failure is provisional (THE STORAGE ROLLOUT). A
missing status, or a `pending` one, keeps the wait going and never reads as success. A status
read that fails is retried at the next poll. The timeout is derived from T's
bundle and its changed set (`chained_timeout.promote_timeout`), and capped at
`promotion_window.VERIFY_CAP_S`.

THE STORAGE ROLLOUT. While `longhorn` is expected, a failure of any other name is provisional
until `flux/longhorn` has read `success` for a grace, or `longhorn` overruns its own timeout
(`storage_rollout.py`).

THE CONTROLLER ROLLOUT. While `flux` is expected, a failure of `flux` or `soak` is provisional:
a later `success` on the same name ends it. With none, `flux`'s turns final after a fixed grace
and `soak`'s at the timeout (`controller_rollout.py`).

THE OTHER TWO HALVES `decide` calls:
  - `wait_settled`, the wait on a verification in flight (the DECIDED marker below);
  - `revertible` and `footprints_match`, the revert rule, which `promote.REVERT_RULE` keeps off.

Like `promote.py`, this module reaches GitHub only through `forge.py`
(scripts/deploy_tools/tests/promote/test_promote_forge_boundary.py).

Run: uv run python scripts/deploy_tools/promote.py verify <sha> --bundle-dir <dir> --prior <sha>
"""

import argparse
import functools
import json
import re
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import assert_never

import yaml


from lib import host_modules
from lib import yaml_fast
from lib.cli_help import ArgumentParser, error
from lib.exit_codes import FAILED, OK, USAGE_ERROR

from ci_verdict import WorkflowRun
from deploy_tools import forge
from deploy_tools import forge_state
from deploy_tools.artifact_retention import (
    HELD_TAG,
    LAST_GOOD_TAG,
    PROD_TAG,
    SUPERSEDING_TAG,
)
from deploy_tools.changed_set import ROOT, changed_set, suspended_tags
from deploy_tools.chained_timeout import promote_timeout
from deploy_tools.kustomizations import kustomization_graph
from deploy_tools.promote_lib import (
    controller_rollout,
    forward_only,
    storage_rollout,
    superseded,
)
from deploy_tools.promote_lib.flux_status import (
    FAILED_STATES,
    STATUS_PREFIX,
    StatusState,
    flux_states,
)
from deploy_tools.promote_lib.verify_handoff import read_handoff, read_recorded

# Re-exported, as `verify.write_handoff`, for `promote.py`'s `hand_off`.
from deploy_tools.promote_lib.verify_handoff import write_handoff as write_handoff
from lib.tag_kinds import split_kind

DIGESTS_FILE = "digests.json"
KUSTOMIZATION_API = "kustomize.toolkit.fluxcd.io/v1"
_SHA = re.compile(r"[0-9a-f]{40}")

# Tolerance for clock skew between the runner that stamped the move and GitHub; a status from an
# earlier promotion of T is older by a whole failed run.
MOVED_AT_SKEW_S = 60

# Each read is one GITHUB_TOKEN call: a 15-minute wait spends 30 of the token's 1,000 an hour.
POLL_S = 30


# DECIDED: a verification in flight is guarded by two checks rather than by joining `verify`
# and `settle` to the `promote` concurrency group. GitHub keeps one pending job per group and
# a newer one cancels it, so a pending `settle` could be evicted with its hold unwritten.
# Unguarded, a second run could move `prod` past a T that `verify` still waits on, Flux would
# never post T's statuses, and the timeout would write a false hold and reset `prod` under the
# second run's verified commit. So `decide` waits while `prod` differs from `last-good` (unless
# `promote_lib/supersede.py` lets T supersede the run, D7), which
# it does only between a run's `tag` and its `settle`, at two HEADs a poll. And `tag` moves
# `prod` only while it still names the digest `decide` read, which closes the gap between one
# run's `decide` and an earlier run's `tag` (promote.yml, the `Move prod` step). A run that
# never settles stalls promotion as `current`, which D2.6d's `PromotionStalled` alert pages.
# When no other promote run past its decide is in progress for LOST_SETTLE_S, the run that
# moved `prod` finished without a `settle`: the wait ends `current` at once and names
# `prod`'s commit and digest (`Settled.lost_settle`). `decide` never moves `last-good` itself:
# its job holds no write to the registry. promote.yml's `reconcile` job, which runs no
# repository code, reads that run's `homelab/promote-verdict` status and moves `last-good` or
# writes the hold. The long form is docs/deploy/flux-deploy-plane.md, *Verification*.
#
# Longer than the `verify` job's timeout-minutes plus `settle`'s, with ten minutes for runner
# queueing, so the wait outlasts any run still verifying
# (the `promote-verify-and-settle-fit-inside-decides-wait` row of
# tests/repo/census_rows/test_census_rows_workflows.py). `verify`'s limit sits just above
# `promotion_window.VERIFY_CAP_S`, so this is 335 + 5 + 10 minutes, and the `promote` job that holds it fits
# inside GitHub's 6-hour job limit with 10 minutes to spare.
IN_FLIGHT_WAIT_S = 350 * 60
IN_FLIGHT_POLL_S = 30

# How long the wait sees no other promote run in progress before it reads `prod` != `last-good`
# as a run that finished without its `settle`. Twice `settle`'s timeout-minutes, so a run
# listing that lags a live run cannot end a wait on a verification still in flight.
LOST_SETTLE_S = 10 * 60

VERDICT_STATUS_CONTEXT = "homelab/promote-verdict"

# A wait that runs the full IN_FLIGHT_WAIT_S reads DEPLOY_HOLD about 700 times and the
# registry's tags two or three times as often, so one 5xx among them would end a wait that
# would have succeeded. A read in the wait that fails with a 5xx is tried
# again, READ_RETRY_S apart, up to READ_ATTEMPTS reads in all. Any other failure, and a
# missing or empty variable, still ends the run at once. The exception is a 404 on one of
# `prod` and `last-good` beside the other, which is read again up to ABSENT_REREADS times.
READ_ATTEMPTS = 3
READ_RETRY_S = 10
ABSENT_REREADS = 3
_SERVER_ERROR = re.compile(r"\bHTTP 5\d\d\b")

# `<T> failed=<names>`, the one hold form the revert rule may pass. `settle` writes it.
_FAILED_HOLD = re.compile(r"([0-9a-f]{40}) failed=([a-z0-9-]+(?:,[a-z0-9-]+)*)")
# A soak verdict covers every service in the changed set, so no footprint shows it reverted.
SOAK = "soak"


def bundle_digests(files: dict[str, bytes] | None) -> object | None:
    """A bundle's parsed `digests.json`, or None when the bundle has none or it is not JSON."""
    raw = (files or {}).get(DIGESTS_FILE)
    try:
        return None if raw is None else json.loads(raw)
    except ValueError:
        return None


def flux_kustomizations(files: dict[str, bytes]) -> list[dict]:
    """Every Flux Kustomization document under the bundle's `flux/`.

    The kustomize `flux/kustomization.yaml` is not one: it is another apiVersion and kind.
    """
    found = []
    for name in sorted(files):
        if not (name.startswith("flux/") and name.endswith(".yaml")):
            continue
        for doc in yaml_fast.safe_load_all(files[name]):
            if (
                isinstance(doc, dict)
                and doc.get("apiVersion") == KUSTOMIZATION_API
                and doc.get("kind") == "Kustomization"
            ):
                found.append(doc)
    return found


def bundle_graph(
    target: dict[str, bytes], docs: list[dict]
) -> tuple[dict[str, list[str]], set[str]]:
    """T's `dependsOn` per Kustomization, and the Kustomizations suspended in T.

    A Kustomization is suspended when its document sets `spec.suspend: true` or when it
    belongs to a tag whose object in T's `digests.json` reads `suspended: true`.
    """
    depends_on, suspended = kustomization_graph(docs)
    tags = suspended_tags(bundle_digests(target))
    suspended |= {name for name in depends_on if split_kind(name)[0] in tags}
    return depends_on, suspended


@dataclass(frozen=True)
class Expected:
    """What `verify` waits on.

    Attributes:
        names: the Kustomizations whose `flux/<name>` status must read `success`, `ROOT`
            included.
        dependents: the members of the changed set that joined through `dependsOn`. Each is
            excused rather than expected when its recorded status on `prod`'s commit read
            `failure`.
        widened: why every name counts as changed, or "" when the digests decided.
        timeout_s: how long to wait.
        storage_grace_s: `storage_rollout.grace_s`, 0 when `longhorn` is not expected.
        storage_rollout_s: `storage_rollout.rollout_s`, 0 when `longhorn` is not expected.
    """

    names: frozenset[str]
    dependents: frozenset[str]
    widened: str
    timeout_s: int
    storage_grace_s: int = 0
    storage_rollout_s: int = 0


def expected_set(target: dict[str, bytes], prod: dict[str, bytes] | None) -> Expected:
    """T's changed set against `prod`, from the two bundles, plus `ROOT`.

    A bundle with no `digests.json`, published before D2.6b, counts as every name changed,
    and so does a first run with no `prod`.

    Raises:
        ValueError: a Kustomization's duration is unreadable, or its `dependsOn` names one
            the bundle does not hold or forms a cycle (`promote_timeout`).
        yaml.YAMLError: a file under `flux/` is not YAML.
    """
    docs = flux_kustomizations(target)
    depends_on, suspended = bundle_graph(target, docs)
    old = bundle_digests(prod) if prod is not None else None
    found = changed_set(bundle_digests(target), old, depends_on, suspended)
    grace = storage_rollout.grace_s(docs, found.names)
    return Expected(
        names=found.names | {ROOT},
        dependents=found.names - found.direct,
        widened=found.widened,
        timeout_s=promote_timeout(docs, found.names),
        storage_grace_s=grace,
        storage_rollout_s=storage_rollout.rollout_s(docs, grace),
    )


def prior_statuses(
    target: dict[str, bytes],
    prod: dict[str, bytes],
    read: Callable[[], dict[str, str]],
) -> dict[str, StatusState]:
    """`decide`'s record: the newest status on `prod`'s commit for each name in the changed set.

    `read` returns the newest status per context on `prod`'s commit. It is called once, and
    only when the changed set holds a dependent, because only a dependent can be excused. A
    name with no status is absent from the record. A bundle whose Kustomizations do not parse
    records nothing: `verify` fails that T on the same bundle before it reads the record.

    Raises:
        Whatever `read` raises, so a failed read is `decide`'s `error` and moves nothing.
    """
    try:
        depends_on, suspended = bundle_graph(target, flux_kustomizations(target))
    except yaml.YAMLError:
        return {}
    found = changed_set(
        bundle_digests(target), bundle_digests(prod), depends_on, suspended
    )
    if not found.names - found.direct:
        return {}
    states = flux_states(read())
    return {name: states[name] for name in sorted(found.names) if name in states}


@dataclass(frozen=True)
class StatusReads:
    """The reads `verify` makes.

    Attributes:
        statuses: the newest status per context on a commit, raising `forge.ForgeError`.
            With a time, it leaves out every status updated before it.
        sleep: waits the given seconds.
        clock: monotonic seconds.
        prod: `prod`'s digest, raising `forge.ForgeError` on a failed read, a 404 included.
            None in place of the callable reads no digest, so no run is ever superseded.
    """

    statuses: Callable[[str, datetime | None], dict[str, str]]
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    prod: Callable[[], str] | None = None


class VerifyVerdict(StrEnum):
    """How `verify` ended, as its `verdict=` step output, which `settle` and `hold` read."""

    GOOD = "good"
    FAILED = "failed"
    SUPERSEDED = "superseded"


@dataclass(frozen=True)
class Verdict:
    """How `verify` ended.

    Attributes:
        verdict: the outcome.
        failed: the names `settle` writes into `<T> failed=<names>`, sorted.
        excused: the dependents left out because their recorded status on `prod`'s commit
            read `failure`.
    """

    verdict: VerifyVerdict
    failed: tuple[str, ...] = ()
    excused: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # Raises ValueError on a value outside VerifyVerdict, where the verdict is built.
        object.__setattr__(self, "verdict", VerifyVerdict(self.verdict))


def already_failing(
    dependents: frozenset[str], recorded: Mapping[str, str]
) -> frozenset[str]:
    """The dependents whose status `decide` recorded on `prod`'s commit read `failure`.

    Only `failure` excuses. An `error`, a `success` or no record keeps the dependent expected.
    """
    return frozenset(
        name for name in dependents if recorded.get(name) == StatusState.FAILURE
    )


def verify(
    reads: StatusReads,
    target: str,
    prior: str,
    expected: Expected,
    since: datetime | None = None,
    poll_s: int = POLL_S,
    recorded: Mapping[str, str] | None = None,
    digest: str = "",
) -> Verdict:
    """Wait on T's statuses for the expected names until one fails, all pass or time runs out.

    Args:
        reads: the status reads, of T alone.
        target: T, the commit `decide` printed. Never the commit that triggered the run.
        prior: `prod`'s commit before the move, or "" on the first run. Printed only.
        expected: what to wait on.
        since: the earliest update a status on T may carry and still count, so a status
            from an earlier promotion of T reads as none. None counts every status.
        poll_s: the seconds between reads.
        recorded: the statuses `decide` recorded on `prod`'s commit before the move, by
            name. None is no record, which excuses nothing.
        digest: T's digest, which `prod` must still name for any verdict but
            `superseded`. Empty reads no digest.
    """
    excused = already_failing(expected.dependents, recorded or {})
    names = sorted(expected.names - excused)
    for name in sorted(excused):
        print(
            f"  verify: excused {name}: {STATUS_PREFIX}{name} read failure on prod's "
            f"commit {prior[:8]} before the move, and T leaves its footprint unchanged"
        )
    print(
        f"  verify: expecting {', '.join(STATUS_PREFIX + n for n in names)} on "
        f"{target[:8]} within {expected.timeout_s}s"
        + (f" (every name: {expected.widened})" if expected.widened else ""),
        flush=True,
    )
    started = reads.clock()
    states: dict[str, StatusState] = {}
    last = ""
    controller = controller_rollout.Window()
    window = storage_rollout.Window(
        names, expected.storage_grace_s, expected.storage_rollout_s
    )

    def moved_past() -> Verdict | None:
        if superseded.moved_past(reads.prod, digest) is None:
            return None
        return Verdict(VerifyVerdict.SUPERSEDED, excused=tuple(sorted(excused)))

    while True:
        if moved := moved_past():
            return moved
        try:
            states = flux_states(reads.statuses(target, since))
            line = ", ".join(f"{n}={states.get(n, 'none')}" for n in names)
        except forge.ForgeError as err:
            line = f"the statuses could not be read: {err}"
        failed = [n for n in names if states.get(n) in FAILED_STATES]
        rolling = controller.provisional(names, failed, reads.clock())
        final = [n for n in failed if n not in rolling]
        if final and not window.provisional(final, states, reads.clock()):
            return moved_past() or Verdict(
                VerifyVerdict.FAILED, tuple(failed), tuple(sorted(excused))
            )
        if failed:
            line += window.note() if final else controller.note()
        if all(states.get(n) == StatusState.SUCCESS for n in names):
            return Verdict(VerifyVerdict.GOOD, excused=tuple(sorted(excused)))
        if line != last:
            print(f"  verify: {line}", flush=True)
            last = line
        if reads.clock() - started >= expected.timeout_s:
            missing = [n for n in names if states.get(n) != StatusState.SUCCESS]
            return moved_past() or Verdict(
                VerifyVerdict.FAILED, tuple(missing), tuple(sorted(excused))
            )
        reads.sleep(poll_s)


def report(target: str, verdict: Verdict, github_output: str | None) -> int:
    """Print the last line, append the step outputs, and return the exit code.

    A failed verdict exits 1 so the run reads red, after its outputs are written for `settle`.
    A superseded one exits 0: the later run's verification owns the outcome.
    """
    failed = ",".join(verdict.failed)
    print(f"target={target} verdict={verdict.verdict} failed={failed}")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as out:
            out.write(f"verdict={verdict.verdict}\nfailed={failed}\n")
    match verdict.verdict:
        case VerifyVerdict.GOOD | VerifyVerdict.SUPERSEDED:
            return OK
        case VerifyVerdict.FAILED:
            return FAILED
        case unknown:
            assert_never(unknown)


def add_parser(
    commands: argparse._SubParsersAction[ArgumentParser],
) -> None:
    """Add the `verify` subcommand to `promote.py`'s subparsers."""
    cmd = commands.add_parser(
        "verify",
        help="wait on T's commit statuses for its changed set (the verify job)",
    )
    cmd.add_argument("target", help="T, the commit decide printed")
    cmd.add_argument(
        "--bundle-dir",
        type=Path,
        required=True,
        help="where decide wrote prod's and T's bundles",
    )
    cmd.add_argument(
        "--prior",
        default="",
        help="prod's commit before the move; empty on a first run",
    )
    cmd.add_argument(
        "--digest",
        default="",
        help="T's digest; prod naming another one ends the wait as superseded",
    )
    cmd.add_argument(
        "--moved-at",
        required=True,
        help="when the tag job moved prod, as ISO 8601 UTC; older statuses on T are ignored",
    )


def run(
    f: forge.Forge,
    args: argparse.Namespace,
    github_output: str | None,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """`promote.py verify`: read the handoff, wait, and report.

    Args:
        f: the clients.
        args: the parsed `verify` arguments.
        github_output: the step-output file `report` writes, or None.
        sleep: waits the given seconds between status reads.
        clock: monotonic seconds, which bound the wait.
    """
    if not _SHA.fullmatch(args.target) or (
        args.prior and not _SHA.fullmatch(args.prior)
    ):
        error(f"verify takes 40-hex commits, not {args.target!r} and {args.prior!r}")
        return USAGE_ERROR
    try:
        moved_at = datetime.fromisoformat(args.moved_at)
    except ValueError:
        moved_at = None
    if moved_at is None or moved_at.tzinfo is None:
        error(
            f"verify: --moved-at {args.moved_at!r} is not an ISO 8601 time with a zone"
        )
        return USAGE_ERROR
    try:
        prod, target = read_handoff(args.bundle_dir)
        expected = expected_set(target, prod)
        recorded = read_recorded(args.bundle_dir)
    except (OSError, ValueError, yaml.YAMLError) as err:
        error(f"verify: the bundles decide handed on: {err}")
        return FAILED
    since = moved_at - timedelta(seconds=MOVED_AT_SKEW_S)
    if args.digest and not re.fullmatch(r"sha256:[0-9a-f]{64}", args.digest):
        error(f"verify: --digest {args.digest!r} is not sha256:<64 hex>")
        return USAGE_ERROR
    reads = StatusReads(
        f.github.statuses,
        sleep,
        clock,
        prod=lambda: f.registry.required_digest(PROD_TAG),
    )
    verdict = verify(
        reads,
        args.target,
        args.prior,
        expected,
        since,
        recorded=recorded,
        digest=args.digest,
    )
    return report(args.target, verdict, github_output)


def revertible(hold: str, enabled: bool) -> tuple[str, frozenset[str]] | None:
    """The held commit and failed names of a hold the revert rule may pass, else None.

    None while the rule is off, for a hold in any form but `<T> failed=<names>`, and for a
    `failed=` hold that names SOAK.
    """
    match = _FAILED_HOLD.fullmatch(hold) if enabled else None
    if match is None:
        return None
    names = frozenset(match.group(2).split(","))
    return None if SOAK in names else (match.group(1), names)


def footprints_match(
    candidate: dict[str, bytes] | None,
    last_good: dict[str, bytes] | None,
    names: frozenset[str],
) -> bool:
    """Whether each name's `footprint` in the candidate's bundle equals `last-good`'s.

    A per-tag kind such as `<tag>-verify` is judged by `<tag>`'s footprint, which counts its
    files. A name that neither `digests.json` keys never matches. No name matches when
    `_unclassified` differs, which `forward_only.changed_tags` counts as every name changed,
    or when either bundle lacks a readable `digests.json`.
    """
    ours = bundle_digests(candidate)
    changed = forward_only.changed_tags(ours, bundle_digests(last_good))
    if changed is None or not isinstance(ours, Mapping):
        return False
    owners = {split_kind(name)[0] for name in names}
    return owners <= ours.keys() - changed


@dataclass(frozen=True)
class Settled:
    """What `wait_settled` read once no verification was in flight, or why the run ends.

    Attributes:
        stop: `(verdict, reason)` when the run ends here, else None.
        held: the revertible hold as `(commit, names)`, or None when DEPLOY_HOLD is `none`.
        prod: `prod`'s digest, or None on a first run, when neither tag exists.
        last_good: `last-good`'s digest, or None on a first run.
        hold: the DEPLOY_HOLD value read, which `tag` compares before it moves `prod`.
        in_flight: `prod`'s run is still verifying, and `supersedable` let T take it over.
        lost_settle: `(commit, digest)` of `prod` when the run that moved it ended without its
            `settle`, for promote.yml's `reconcile` job. None otherwise, and None when
            `prod`'s commit could not be read.
    """

    stop: tuple[str, str] | None = None
    held: tuple[str, frozenset[str]] | None = None
    prod: str | None = None
    last_good: str | None = None
    hold: str = "none"
    in_flight: bool = False
    lost_settle: tuple[str, str] | None = None


def _read[T](read: Callable[[], T], what: str, sleep: Callable[[float], None]) -> T:
    """What `read` returns, read again after a 5xx up to READ_ATTEMPTS reads.

    Args:
        read: one read of DEPLOY_HOLD or of a tag's digest.
        what: the name the retry message gives the read.
        sleep: waits READ_RETRY_S between reads.

    Raises:
        forge.ForgeError: the read failed with anything but a 5xx, or with a 5xx on every
            attempt.
    """
    for _ in range(READ_ATTEMPTS - 1):
        try:
            return read()
        except forge.ForgeError as err:
            if not _SERVER_ERROR.search(str(err)):
                raise
            print(
                f"promote.py: reading {what} failed ({err}); retrying in {READ_RETRY_S}s",
                file=sys.stderr,
            )
            sleep(READ_RETRY_S)
    return read()


def _read_tags(
    digest: Callable[[str], str | None],
    not_found: Callable[[str], str],
    sleep: Callable[[float], None],
) -> tuple[str | None, str | None]:
    """The digests `prod` and `last-good` name, both None on a first run and never just one.

    One tag that reads absent beside the other is read again up to ABSENT_REREADS times,
    READ_RETRY_S apart, because GHCR has answered 404 for a tag that exists.

    Raises:
        forge.ForgeError: a read failed (`_read`), or exactly one tag still reads absent
            after its re-reads (`forge.require_first_run`).
    """
    found = {
        tag: _read(functools.partial(digest, tag), tag, sleep)
        for tag in (PROD_TAG, LAST_GOOD_TAG)
    }
    for reread in range(1, ABSENT_REREADS + 1):
        absent = [tag for tag, named in found.items() if named is None]
        if len(absent) != 1:
            break
        [tag] = absent
        print(
            f"promote.py: {tag} reads absent beside the other tag ({not_found(tag)}); "
            f"reading it again in {READ_RETRY_S}s ({reread} of {ABSENT_REREADS})",
            file=sys.stderr,
        )
        sleep(READ_RETRY_S)
        found[tag] = _read(functools.partial(digest, tag), tag, sleep)
    prod, last_good = found[PROD_TAG], found[LAST_GOOD_TAG]
    forge.require_first_run(prod, last_good, not_found)
    return prod, last_good


# DECIDED: a hold without a reset (H1.1b) leaves `prod` on the failed T while `last-good` stays
# behind, and that difference outlives the operator's clear of DEPLOY_HOLD. So `settle` tags
# T's digest `held` when it leaves `prod` there, and a `prod` that names the `held` digest is
# settled, not in flight. `prod` never returns to that digest once it moves on: it moves only
# forward, or back to `last-good`, which T never became. Without the tag, every run after the
# clear would wait IN_FLIGHT_WAIT_S and end `current`.
def wait_settled(
    hold: Callable[[], str | None],
    digest: Callable[[str], str | None],
    not_found: Callable[[str], str],
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    revert_rule: bool,
    supersedable: Callable[[str], bool] | None = None,
    other_runs: Callable[[], list[WorkflowRun]] | None = None,
    prod_commit: Callable[[], str | None] | None = None,
) -> Settled:
    """Read DEPLOY_HOLD, then wait while `prod` and `last-good` name different digests.

    Each poll re-reads the hold, so a `failed=` hold that a `settle` writes ends the wait. A
    `prod` that names the `held` tag's digest ends it too: a hold without a reset settled it.
    A read of the hold or a digest that fails with a 5xx is retried (`_read`) before it ends
    the run, and so is the `superseding` digest read that `supersedable` makes. A 404 on one
    of `prod` and `last-good` beside the other is retried too (`_read_tags`).

    Args:
        hold: DEPLOY_HOLD's value, or None when the variable is missing.
        digest: the digest a tag names, or None when the tag is absent.
        not_found: the trace of a tag's latest 404 (`forge.Registry.not_found`), which the
            error for a tag absent beside the other names.
        sleep: waits the given seconds.
        clock: monotonic seconds.
        revert_rule: whether a `failed=` hold may be passed.
        supersedable: whether T may take over the run that `prod`'s digest names (D7). When
            it answers True under a `none` hold, the wait ends at once with `in_flight`.
        other_runs: the other promote runs in progress past their `promote` job, so not a
            later run queued behind this one. Once it has answered none for
            LOST_SETTLE_S, the wait ends `current` with `lost_settle`'s reason.
        prod_commit: the commit `prod` names, which that reason quotes.

    Raises:
        Whatever `hold`, `digest` and `supersedable` raise, other than a 5xx they recover
        from within READ_ATTEMPTS reads.
        forge.ForgeError: exactly one of `prod` and `last-good` still reads absent after its
            re-reads (`forge.require_first_run`).
    """
    started = clock()
    idle_since: float | None = None
    while True:
        read = forge_state.parse_hold(_read(hold, forge_state.HOLD_VARIABLE, sleep))
        if read.value is None:
            return Settled(("error", f"{forge_state.HOLD_VARIABLE} does not exist"))
        value = read.value
        if not value:
            return Settled(("error", f"{forge_state.HOLD_VARIABLE} is empty"))
        held = None if read.clear else revertible(value, revert_rule)
        if not read.clear and held is None:
            return Settled(("held", f"{forge_state.HOLD_VARIABLE}={value}"))
        prod, last_good = _read_tags(digest, not_found, sleep)
        if last_good is None or prod is None or prod == last_good:
            return Settled(None, held, prod, last_good, value)
        if _read(lambda: digest(HELD_TAG), HELD_TAG, sleep) == prod:
            return Settled(None, held, prod, last_good, value)
        if (
            supersedable is not None
            and read.clear
            and _read(functools.partial(supersedable, prod), SUPERSEDING_TAG, sleep)
        ):
            return Settled(None, held, prod, last_good, value, in_flight=True)
        if other_runs is not None:
            if _other_runs_live(other_runs, sleep):
                idle_since = None
            elif idle_since is None:
                idle_since = clock()
            elif clock() - idle_since >= LOST_SETTLE_S:
                commit = _read(prod_commit, PROD_TAG, sleep) if prod_commit else None
                return Settled(
                    ("current", lost_settle(prod, last_good, commit)),
                    last_good=last_good,
                    lost_settle=(commit, prod) if commit else None,
                )
        waited = int(clock() - started)
        if waited >= IN_FLIGHT_WAIT_S:
            return Settled(
                (
                    "current",
                    f"prod {prod} is still not last-good {last_good} after {waited}s: "
                    "a verification started and never settled",
                )
            )
        print(
            f"promote.py: prod {prod} is not last-good {last_good}, so a verification is "
            f"in flight; waiting {IN_FLIGHT_POLL_S}s",
            file=sys.stderr,
        )
        sleep(IN_FLIGHT_POLL_S)


def _other_runs_live(
    other_runs: Callable[[], list[WorkflowRun]], sleep: Callable[[float], None]
) -> bool:
    """Whether another promote run is in progress, reading True when the listing fails.

    The listing only names a stall, so a failed read keeps the wait going rather than ending
    a wait that would have promoted.
    """
    try:
        return bool(_read(other_runs, "the in-progress promote runs", sleep))
    except forge.ForgeError as err:
        print(
            f"promote.py: listing the in-progress promote runs failed ({err}); "
            "waiting as though one is in progress",
            file=sys.stderr,
        )
        return True


def lost_settle(
    prod: str, last_good: str, commit: str | None, no_reset_hold: str = ""
) -> str:
    """The reason for a `prod` that differs from `last-good` with no promote run in progress.

    The run that moved `prod` ended without a `settle` that moved `last-good` or wrote a hold,
    as when GitHub never created the job. This run's `reconcile` job acts on the
    `homelab/promote-verdict` status, and the operator's two ways out cover a `reconcile`
    that fails. `no_reset_hold` is `settle`'s hold for a `prod` that changes a snapshot role
    or a forward-only tag; the second way out then writes it and tags `prod` held, never a
    reset.
    """
    commit = commit or "<prod's commit>"
    repo = forge_state.REPOSITORY
    artifact = f"oci://{forge_state.REGISTRY}/{forge_state.ARTIFACT}@{prod}"
    otherwise = (
        f"and reset (operator-only): gh variable set {forge_state.HOLD_VARIABLE} --body "
        f"'{commit} unverified' -R {repo}, then gh workflow run promote.yml -R {repo} "
        "--ref master -f reset_to_last_good=true, then clear the hold once the reset lands"
    )
    if no_reset_hold:
        otherwise = (
            f"without a reset (operator-only), because {commit} changes a snapshot role or "
            f"a forward-only tag: gh variable set {forge_state.HOLD_VARIABLE} --body "
            f"'{no_reset_hold}' -R {repo}, then flux tag artifact {artifact} --tag held. "
            "Do not reset prod"
        )
    return (
        f"prod {prod} is still not last-good {last_good}, and no other promote run past its "
        f"decide has been in progress for {LOST_SETTLE_S}s: the run that moved prod to {commit} ended "
        "without a settle that moved last-good or wrote a hold. This run's reconcile job "
        f"reads {VERDICT_STATUS_CONTEXT} on {commit}: good moves last-good, anything else "
        "writes settle's hold. If reconcile fails and that run's verify job "
        "logged verdict=good, move "
        f"last-good (operator-only): flux tag artifact {artifact} --tag last-good. "
        f"Otherwise hold {otherwise}"
    )
