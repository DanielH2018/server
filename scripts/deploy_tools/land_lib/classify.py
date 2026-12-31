"""Steps 1 and 1½: the merge commit, and what this PR reaches -- read BEFORE any wait.

A PR that reaches no service tag, no rotated secret, no host package and no path that may
move the bundle has nothing to wait for, and CI on the merge commit is not this landing's gate.
A host package applies a setup-plane change, and `host_wait` waits for that host.
"""

import os
import shlex
from collections.abc import Callable

from deploy_tools.land_lib.landing import BRANCH, Classification, Landing
from deploy_tools.land_lib.fresh import (
    CHILD_ENV,
    FRESH_FLAG,
    GradeFresh,
    LandFresh,
    grading_argv,
)
from deploy_tools.land_lib.own_checkout import OWN_CHECKOUT
from deploy_tools.land_lib.outcome import Cause, Outcome, Verdict, say
from deploy_tools.land_lib.land_tags import DeriveSource
from deploy_tools.land_lib.pr_json import PrView
from lib.path_kinds import moves_the_bundle
from lib.exit_codes import LAND_BAD_ARGS
from renderer.renderer_lib.host_inputs import HOST_INPUTS


def _classified[**P, R](
    ln: Landing, label: str, fn: Callable[P, R], *args: P.args, **kwargs: P.kwargs
) -> R:
    """Run one classification helper bash ran as a subprocess, guarded the way it was.

    bash: `X=$(... land_tags.py ...) || die "<label> failed" 1`. In-process, an unhandled
    exception (a `yaml.YAMLError` reading `host_vars`, say) would otherwise surface as a
    bare traceback instead of `land: <label> failed`. `Outcome` is let through unfiltered:
    a helper that calls `ln.die` itself must not be relabelled as a classification failure.
    """
    try:
        return fn(*args, **kwargs)
    except Outcome:
        raise
    except Exception:
        ln.die(f"{label} failed", 1)


def resolve(ln: Landing) -> None:
    """Step 1: the merge commit, and a fresh origin/master in the primary checkout."""
    ln.ledger.t_merged = ln.tools.clock()
    sha = (ln.view("mergeCommit").get("mergeCommit") or {}).get("oid") or ""
    if not sha:
        ln.die(f"PR #{ln.opts.pr} has no merge commit — is it merged?", 1)
    ln.merge_sha = sha
    ln.ledger.merge_sha = sha
    say(f"merge commit {sha}")
    ln.fetch_branch()


def _stale_code_reason(stale: list[str] | None, base: str) -> str:
    """Why land.py's checkout lags `base`, from `tools.stale_code`; "" when it does not."""
    if stale == []:
        return ""
    if stale:
        return f"its landing code is older than master's: {', '.join(stale)}"
    return f"git could not compare its landing code with {base}"


def code_lags_master(ln: Landing) -> str:
    """Why land.py's checkout lags a freshly fetched origin/master; "" when it does not."""
    ln.fetch_branch()
    base = f"origin/{BRANCH}"
    return _stale_code_reason(ln.tools.stale_code(base), base)


def refuse_stale_code_before_merge(ln: Landing) -> None:
    """Stop `await_merge` merging the PR from a checkout of land.py that lags origin/master.

    `refuse_stale_code` runs after the merge, so on its own a stale checkout's merge wait
    would merge the PR first. The base is all of master, the PR not yet on it. The
    fetch runs in the primary, and land.py's checkout reads it because it is a worktree of the
    primary and shares its refs.

    DECIDED: before the merge, a stale checkout re-runs the landing from a fresh checkout of
    origin/master without asking, because a session's worktree does not follow master and the
    answer to a refusal is always the same command with `--fresh`.

    The re-run happens once. The landing a fresh checkout runs (`CHILD_ENV`) refuses when
    master has moved again, so no landing loops. A lander unit runs a fixed command line, and
    a comparison git could not make proves nothing, so both still refuse. A lander unit's
    refusal carries the cause `checkout-behind` and the commit its checkout needs.

    Raises:
      LandFresh: the checkout lags master; land.py re-runs the landing from a fresh checkout.
      Outcome: `refused`, under a lander unit, in a landing a fresh checkout runs, or when
        git could not compare.
    """
    ln.fetch_branch()
    base = f"origin/{BRANCH}"
    stale = ln.tools.stale_code(base)
    if stale == []:
        return
    where = (
        f"this landing runs from {OWN_CHECKOUT}, and {_stale_code_reason(stale, base)}"
    )
    reran = CHILD_ENV in os.environ
    if stale and not ln.opts.policy_active and not reran:
        raise LandFresh(
            f"{where}. Nothing is merged, so the landing of PR #{ln.opts.pr} re-runs from "
            f"a fresh checkout of {base}"
        )
    if stale and reran:
        ln.ledger.cause = Cause.MASTER_MOVED
    elif stale:
        ln.ledger.cause = Cause.CHECKOUT_BEHIND
        ln.ledger.needs = ln.tools.newest_code(base)
    if reran:
        rerun = (
            f"that checkout of {base} was made for this landing, so master moved again; "
            "re-run the same land.sh command"
        )
    else:
        rerun = (
            f"re-run the same land.sh command with `{FRESH_FLAG}`, which lands from a "
            f"checkout of {base} it makes and removes itself"
        )
    ln.die(f"{where}. Nothing is merged; {_unit_rerun(ln) or rerun}", 1)


def refuse_stale_code(ln: Landing) -> None:
    """Move the grading to master's landing code when land.py's checkout lacks a change to it.

    The base is the merge commit's first parent: master as it stood before this PR. The PR's
    own changes are left out because the lander units that ship PRs run from a checkout made
    before the merge, the primary. Against the merge itself, every PR editing landing code would be stale there.
    The cost: such a PR that also moves a layout is not caught landing from an older checkout.
    A rebase merge of a PR that edits landing code puts its earlier commits in the base and is
    stale too; land.sh squash-merges.

    A re-land, which found the PR merged, also compares the commits master took after the
    merge, which again leaves the PR's own out. A landing that merges the PR itself skips
    that comparison: it compared all of master before the merge, and the batch members it
    merges next may edit landing code. So does a landing a fresh checkout runs (`CHILD_ENV`),
    or it would re-run each time master moved.

    DECIDED: after the merge, a stale checkout hands the grading to a fresh checkout without
    asking, because the only answer to a refusal is the same `--fresh` re-run, which waits on
    master CI again.

    A lander unit cannot take `--fresh`, and a comparison git could not make proves nothing,
    so both still refuse here.

    Raises:
      GradeFresh: the checkout lags master; land.py runs the grading from a fresh checkout.
      Outcome: `refused`, under a lander unit or when git could not compare.
    """
    pre_merge = base = f"{ln.merge_sha}^1"
    stale = ln.tools.stale_code(base)
    reland = not ln.direct_merge_subject and CHILD_ENV not in os.environ
    if stale == [] and reland:
        base = f"origin/{BRANCH}"
        stale = ln.tools.stale_code(base, after=ln.merge_sha)
    if stale == []:
        return
    what = _stale_code_reason(stale, base)
    if stale and not ln.opts.policy_active:
        raise GradeFresh(
            grading_argv(ln.opts, ln.opts.since or pre_merge),
            f"this landing runs from {OWN_CHECKOUT}, and {what}. PR #{ln.opts.pr} is "
            f"merged, so a checkout of origin/{BRANCH} grades it",
        )
    # Quoted: zsh's extendedglob reads the `^` in `<sha>^1` as a glob and refuses the line.
    since = shlex.quote(ln.opts.since or pre_merge)
    rerun = f"land.sh --pr {ln.opts.pr} --since {since} {FRESH_FLAG}"
    ln.die(
        f"this landing runs from {OWN_CHECKOUT}, and {what}. PR #{ln.opts.pr} is merged, "
        "and this landing graded nothing; "
        + (
            _unit_rerun(ln)
            or f"re-run it as `{rerun}`, which lands from a checkout of origin/{BRANCH} it "
            "makes and removes itself"
        ),
        1,
    )


def _unit_rerun(ln: Landing) -> str:
    """The re-run a lander unit's caller can make, or "" outside a unit.

    The unit runs a fixed command line and its caller's `land.sh` refuses `--fresh`
    (`handoff.refused_flags`), so the remedy is the next run of the checkout-sync timer.
    """
    if not ln.opts.policy_active:
        return ""
    return (
        f"a lander unit cannot take `{FRESH_FLAG}`, so re-run the same land.sh command once "
        f"{OWN_CHECKOUT} carries origin/{BRANCH}; homelab-checkout-sync fast-forwards the "
        "primary checkout every 10 minutes"
    )


def pr_range(ln: Landing, head: str) -> str:
    """`<merge-base>..<head>` for the PR's own `head`, or '' when it cannot be read.

    `--since` covers every other session's merged work, and `MERGE_SHA^` is wrong for a
    rebase merge of a multi-commit PR. The head's merge base
    with the merge commit is the branch point under every merge method. Any step failing
    leaves the range empty, which keeps every comment-only edit loud -- the direction a
    wrong answer must fall. The fetch only brings the commits: `FETCH_HEAD` is one file that
    every landing on the host writes.
    """
    ref = f"refs/pull/{ln.opts.pr}/head"
    fetched = ln.git("fetch", "-q", "--no-write-fetch-head", "origin", ref)
    if head and fetched.returncode == 0:
        base = ln.git("merge-base", head, ln.merge_sha)
        if base.returncode == 0 and base.stdout.strip():
            return f"{base.stdout.strip()}..{head}"
    say(
        f"could not read PR #{ln.opts.pr}'s own range — no comment-only edit is read as quiet"
    )
    return ""


def _touched(ln: Landing, view: PrView, recorded: str) -> list[str]:
    """Every path the PR touches: git's list where GitHub cut its own, or GitHub's."""
    listed = [f["path"] for f in view.get("files", [])]
    if recorded and view.get("changedFiles", len(listed)) != len(listed):
        diff = ln.git("diff", "--no-renames", "--name-only", recorded)
        if diff.returncode == 0:
            return diff.stdout.splitlines()
    return listed


def _declared_at_merge(ln: Landing) -> set[str] | None:
    """The tags `containers_list` declares at the merge commit, or None when the read failed.

    Asked of the MERGE COMMIT, not of a checkout: a PR that adds a role and its
    `containers_list` entry together is absent from every tree until checkout-sync fast-forwards.
    Every reader falls back to its own tree on None.

    The PR may itself hold the code that reads its new list, which this checkout then lacks. A
    fresh checkout has that code, so the landing hands the grading over once. The landing that
    checkout runs merges nothing and hands nothing over.

    Raises:
      GradeFresh: the read failed and a fresh checkout has not been tried.
    """
    declared = _classified(
        ln, "declared-tag read", ln.tools.declared_at, ln.merge_sha, ln.opts.primary
    )
    if declared is None:
        why = (
            f"could not read the k8s service list at {ln.merge_sha[:8]} (is this checkout "
            "older than that commit?)"
        )
        untried = bool(ln.direct_merge_subject) or CHILD_ENV not in os.environ
        if untried and not ln.opts.policy_active:
            since = ln.opts.since or f"{ln.merge_sha}^1"
            raise GradeFresh(
                grading_argv(ln.opts, since),
                f"{why}, so a checkout of origin/{BRANCH} grades it",
            )
        say(f"{why} — classifying against this checkout instead")
    return declared


def classify(ln: Landing) -> None:
    """Tags and the note a hand must act on."""
    c = ln.classifier
    view = ln.view("files,changedFiles,headRefOid")
    files = view.get("files", [])
    paths = [f["path"] for f in files]
    recorded = pr_range(ln, view.get("headRefOid", ""))
    quiet = c.quiet_paths(paths, recorded)
    # `--tags` named the services, so the operator's list wins over a derivation and the note is
    # left unread.
    declared = None if ln.resolved_tags else _declared_at_merge(ln)
    plane = (
        ""
        if ln.resolved_tags
        else _classified(
            ln,
            "plane classification",
            c.plane_note,
            _touched(ln, view, recorded),
            recorded,
            ln.merge_sha,
        )
    )
    ln.classification = Classification(
        pr_paths=tuple(paths),
        pr_range=recorded,
        quiet=frozenset(quiet),
        declared=None if declared is None else frozenset(declared),
        plane=plane,
    )
    if ln.resolved_tags:
        return
    # -1 rather than 0: `gh` omitting the field must not read as agreement with an empty
    # file list, which would silently license a zero-tag deploy.
    tags, source = _classified(
        ln,
        "tag derivation",
        c.derive,
        paths,
        view.get("changedFiles", -1),
        declared,
        quiet=quiet,
    )
    ln.resolved_tags = list(tags)
    if source == DeriveSource.FALLBACK:
        if not ln.opts.since:
            ln.die(
                "PR file list was truncated and no --since was given — rerun with --since <pre-merge-sha>",
                LAND_BAD_ARGS,
            )
        ln.needs_diff = True
        say(
            f"file list truncated; deriving from the diff since {ln.opts.since} in step 4"
        )


def reaches_host_inputs(ln: Landing) -> bool:
    """Whether a changed path falls under a member of `HOST_INPUTS`: the PR MAY reach a host.

    It runs no renderer: resolve reads the merge commit before master CI, and nothing at that
    point may run the merge commit's code. `host_wait.host_targets` renders after CI and says
    which hosts differ.

    A file list `gh` truncated (`needs_diff`) cannot rule a host input out, so it counts as a
    candidate and the render after CI decides.
    """
    return ln.needs_diff or any(
        path.startswith(HOST_INPUTS) for path in ln.classification.pr_paths
    )


def shortcut_if_nothing(ln: Landing) -> None:
    """A PR reaching no tag, no plane and no host candidate has nothing to wait for.

    A PR whose paths may move the bundle (`lib.path_kinds.moves_the_bundle`) reaches none of
    them and goes on: only a render after master CI says whether it did (`bundle_moved.py`).
    """
    cl = ln.classification
    if not (
        ln.resolved_tags
        or ln.plane
        or ln.needs_diff
        or ln.host_candidate
        or moves_the_bundle(cl.pr_paths)
    ):
        ln.finish(
            Verdict.NOTHING_TO_DEPLOY,
            0,
            f"PR #{ln.opts.pr} touched no service",
        )
