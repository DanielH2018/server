"""The promotion wait: a k8s tag lands through `promote` and Flux.

Flux applies every k8s `containers_list` entry once `promote` moves `prod`. `split_k8s` therefore
takes every such tag out of `resolved_tags`. A tag `--tags` named is kept for the
wait, and a tag this PR's paths named is dropped. `deploy.py` decides whether the landing waits
at all. For one that does, land-wait's changed set, read from the two `digests.json` files,
names the tags the health gate reads (`WaitResult.tags`). A PR
that changes the promotion's code and no bundle file waits on `homelab` alone and gates no tag.
docs/deploy/landing/landing.md, *Which landings wait on promotion*, is the operator's view.

`wait_on_promotion` runs `promote_lib/wait.py:land_wait` on the merge commit. Its outcomes map to a
landing's words:

| land-wait | Verdict | Cause | Exit |
|---|---|---|---|
| settled | the landing goes on to the health gate | -- | -- |
| deploy-failed | `deploy-failed` | `promote-held`, or `soak-failed` for R's `flux/soak` | 1 |
| gave-up | `deferred` | `promote-timeout` | 75 |
| not run, because the merge's promotion stopped before its CI passed | `deferred` | `promote-stopped` | 75 |
| gave-up, no kubectl or kubeconfig | `deferred` | `gate-unreadable` | 75 |
| unchanged: a hold is set and the PR changes no service | `nothing-to-deploy`, or the next steps when a host package changed | -- | 0 |
| suspended | `nothing-to-deploy`, or the next steps when a host package changed | -- | 0 |
| suspended, with a plane or other hosts owed | `needs-manual-apply` | -- | 1 |

`gave-up` keeps the closed verdict set: it prints `deferred` beside `PROMOTE_TIMEOUT_NOTE`, and
`land_probe` reads the note and reports the landing as `gave-up`, a resume point, rather than as
the ordinary deferral that clears on its own.

`suspended` means every published tag of the PR is suspended at the merge commit, so Flux
applies nothing for them until a PR resumes them (D5.1d). A settled wait may name suspended
tags too, when only some were. Either way the gate leaves the suspended tags out.
"""

import subprocess
from collections.abc import Sequence
from typing import assert_never


from deploy_tools.await_ci import promote_command
from deploy_tools.land_lib import hold_clear, stopped_promotion
from deploy_tools.land_lib.landing import Landing
from deploy_tools.land_lib.transitions import KUSTOMIZATIONS
from deploy_tools.land_lib.outcome import (
    PROMOTE_TIMEOUT_NOTE,
    Cause,
    Verdict,
    host_not_waited_note,
    say,
)
from deploy_tools.promote_lib.wait import WaitVerdict


def gated_tags(ln: Landing) -> list[str]:
    """The tags the health verdict gates: those a promotion applied.

    A tag suspended at the merge commit is left out, as Flux applied nothing for it.
    """
    return [t for t in ln.flux_tags if t not in ln.suspended_tags]


# What `FluxReads.k8s_tags_at` raises when the service list cannot be read.
OWNER_READ_ERRORS = (ValueError, subprocess.SubprocessError, OSError)

# The most tags one landing line lists; a broader set prints as a count.
TAGS_LISTED_UP_TO = 10


def split_k8s(ln: Landing) -> None:
    """Take every k8s tag out of `resolved_tags`; a `--tags` one joins `flux_tags` for the wait.

    The k8s entries are read at the merge commit, the tree this landing deploys, because the
    primary checkout may not carry the PR yet. An unreadable list ends the landing: reading it
    as no k8s tag would report each tag as matching no entry.

    A path-derived tag is a guess at what the render moves. A `tasks/`-only change moves no
    bundle file, and a shared builder moves tags no path names, so the landing waits on
    land-wait's changed set instead and gates what it read.
    """
    if not ln.resolved_tags:
        return
    try:
        declared = ln.tools.flux.k8s_tags_at(ln.opts.primary, ln.merge_sha)
    except OWNER_READ_ERRORS as exc:
        ln.die(
            f"could not read which tags Flux applies at {ln.merge_sha[:12]}, so this "
            f"landing graded nothing: {exc}",
            1,
        )
    k8s = [tag for tag in ln.resolved_tags if tag in declared]
    if not k8s:
        return
    ln.resolved_tags = [tag for tag in ln.resolved_tags if tag not in declared]
    ln.named_k8s_tags = k8s
    if ln.opts.tags:
        ln.flux_tags = k8s
        for tag in k8s:
            say(f"{tag}: a k8s entry, so it lands through promote and Flux")
        return
    say(
        f"{','.join(k8s)}: named by this PR's paths; the promotion's changed set names the "
        "tags this landing gates"
    )


def _flux_owned(ln: Landing, tags: Sequence[str]) -> list[str]:
    """The k8s tags at the merge commit among `tags`, which the gate may ask about.

    A widened changed set names every Kustomization the cluster lists, so this keeps a name
    that is no deploy tag away from `probe.py health`. An unreadable service list keeps
    every name and says so: a gate asked too much fails loudly, one asked too little passes.
    """
    if not tags:
        return []
    try:
        declared = ln.tools.flux.k8s_tags_at(ln.opts.primary, ln.merge_sha)
    except OWNER_READ_ERRORS as exc:
        say(
            f"could not read which tags Flux applies at {ln.merge_sha[:12]} ({exc}); gating every changed name"
        )
        return list(tags)
    return [tag for tag in tags if tag in declared]


DEADLINE_RESERVE_S = 600


def wait_cap(ln: Landing) -> float | None:
    """The seconds the promotion wait may take before `LAND_DEADLINE`, or None with none set."""
    if not ln.opts.deadline:
        return None
    spent = ln.tools.clock() - ln.ledger.t_start
    return max(0.0, ln.opts.deadline - spent - DEADLINE_RESERVE_S)


def _print_what_else_it_owes(ln: Landing) -> None:
    """The notes a landing ended by this wait never reaches: the health step and the host wait."""
    if ln.plane:
        print(f"  it needs applying by hand: {ln.plane}")
    if ln.host_targets:
        print(host_not_waited_note(ln.host_targets))


def changed_set_line(tags: Sequence[str], named: list[str], widened: bool) -> str:
    """The line that reports the changed set's tags without repeating ones already printed.

    The PR's own tags were named once already, so a set that grew from them lists only the
    rest. A set nothing named, or one widened to every Kustomization, lists its tags only up
    to `TAGS_LISTED_UP_TO`; the health count and `--verdict-file` carry a bigger one.
    """
    line = f"the changed set names {len(tags)} tag(s)"
    if named and not widened:
        extras = [t for t in tags if t not in named]
        return f"{line}, beyond this PR's own: {','.join(extras)}" if extras else line
    return f"{line}: {','.join(tags)}" if len(tags) <= TAGS_LISTED_UP_TO else line


def wait_on_promotion(ln: Landing) -> None:
    """Wait until a promotion covers the merge commit; return on `settled`, else end the landing.

    `flux_tags` becomes `WaitResult.tags`, so the health gate and the ledger read what the
    promotion applied rather than what the PR's paths named. A tag the applied bundle no longer
    lists is gone from it, one `--tags` named included.
    """
    pr, sha = ln.opts.pr, ln.merge_sha
    named = f" ({','.join(ln.flux_tags)})" if ln.flux_tags else ""
    if stopped_promotion.stopped(ln):
        _print_what_else_it_owes(ln)
        ln.ledger.cause = Cause.PROMOTE_STOPPED
        ln.finish(
            Verdict.DEFERRED,
            75,
            f"PR #{pr}, {sha} — its promotion stopped before the commit's CI passed, so "
            f"nothing applies it until the next merge. Dispatch it with {promote_command(sha)}, "
            "then re-run",
        )
    if ln.opts.clear_deploy_hold:
        hold_clear.clear(ln)
    say(f"waiting until a promotion covers {sha[:12]}{named}")
    # DECIDED: 2026-11-28, the operator's ruling on #10538. A landing whose changed set reads
    # `homelab` alone gives its slot up and waits on to its verdict, so the next landing takes
    # the slot.
    result = ln.tools.flux.land_wait(
        sha,
        list(ln.flux_tags),
        ln.opts.primary,
        wait_cap(ln),
        ln.opts.window_grace,
        ln.give_up_slot,
        ln.transitions.counter(KUSTOMIZATIONS),
    )
    ln.flux_tags = _flux_owned(ln, result.tags)
    ln.moved_tags, ln.widened = list(result.moved), result.widened
    # Before any `finish` below, so a failed landing's ledger line names the changed set.
    ln.ledger.tags_label = ",".join(ln.flux_tags)
    tags = ",".join(ln.flux_tags) or "homelab"
    if result.tags:
        say(changed_set_line(result.tags, ln.named_k8s_tags, bool(result.widened)))
    if result.widened:
        say(f"land-wait waited on every Kustomization: {result.widened}")
    if result.suspended:
        ln.suspended_tags = list(result.suspended)
        say(
            f"suspended at {sha[:12]}, so neither waited on nor gated: "
            + ", ".join(result.suspended)
        )
    if result.verdict != WaitVerdict.SETTLED:
        print(f"  {result.detail}")
    match result.verdict:
        case WaitVerdict.SETTLED:
            say(f"promoted: {result.detail}")
            return
        case WaitVerdict.UNCHANGED:
            return
        # A changed host package still goes to the host wait, and a plane owed a hand ends
        # `needs-manual-apply`.
        # DECIDED: `suspended`, every published tag suspended, ends the landing as
        # `nothing-to-deploy`, exit 0, because the suspend PR itself ends here. Exit 75 would be
        # wrong: a re-run waits on the same suspended tag again.
        case WaitVerdict.SUSPENDED:
            if ln.host_targets and not ln.plane:
                return
            if ln.plane:
                _print_what_else_it_owes(ln)
                ln.finish(
                    Verdict.NEEDS_MANUAL_APPLY,
                    1,
                    f"PR #{pr}, {sha} — {result.detail}. The landing gated none of {tags}, "
                    "and what it owes a hand is above",
                )
            ln.finish(
                Verdict.NOTHING_TO_DEPLOY,
                0,
                f"PR #{pr}, {sha} — {result.detail}. The landing gated none of {tags}",
            )
        case WaitVerdict.DEPLOY_FAILED if result.cause == Cause.SOAK_FAILED:
            _print_what_else_it_owes(ln)
            ln.ledger.cause = Cause.SOAK_FAILED
            ln.finish(
                Verdict.DEPLOY_FAILED,
                1,
                f"PR #{pr}, {sha} — the soak failed on {result.revision[:12]}, so promote's "
                f"verify holds it and {tags} is not verified",
            )
        case WaitVerdict.DEPLOY_FAILED:
            _print_what_else_it_owes(ln)
            ln.ledger.cause = Cause.PROMOTE_HELD
            ln.ledger.hold_sha, ln.ledger.hold_owner = (
                result.hold_sha,
                result.hold_owner,
            )
            ln.finish(
                Verdict.DEPLOY_FAILED,
                1,
                f"PR #{pr}, {sha} — DEPLOY_HOLD holds promotion, so {tags} is not applied",
            )
        case WaitVerdict.GAVE_UP if result.cause == Cause.GATE_UNREADABLE:
            _print_what_else_it_owes(ln)
            ln.ledger.cause = Cause.GATE_UNREADABLE
            ln.finish(
                Verdict.DEFERRED,
                75,
                f"PR #{pr}, {sha} — this host could not read the cluster, so the promotion "
                f"wait ended at once; {tags} not verified",
            )
        case WaitVerdict.GAVE_UP:
            _print_what_else_it_owes(ln)
            print(PROMOTE_TIMEOUT_NOTE)
            ln.ledger.cause = Cause.PROMOTE_TIMEOUT
            ln.finish(
                Verdict.DEFERRED,
                75,
                f"PR #{pr}, {sha} — no promotion covered it in time; {tags} not yet applied",
            )
        case unknown:
            assert_never(unknown)
