"""Steps 1 and 1½: the merge commit, and what this PR reaches -- read BEFORE any wait.

A PR that reaches no service tag, no rotated secret, no host package and no path that may
move the bundle has nothing to wait for, and CI on the merge commit is not this landing's gate.
A host package applies a setup-plane change, and `host_wait` waits for that host.
"""

from collections.abc import Callable
from typing import NoReturn

from deploy_tools.land_lib.landing import BRANCH, Classification, Landing
from deploy_tools.land_lib.fresh import Renew, grading_argv
from deploy_tools.land_lib.outcome import Outcome, Verdict, say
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


def grade_with_masters_code(ln: Landing) -> None:
    """Go on with master's landing code when this landing merged its PR with older code.

    The base is the merge commit's first parent, master as it stood before this PR, so a PR that
    edits landing code is graded by the code that merged it.

    Only a landing that waited for its merge asks. One started for a merged PR has just made its
    checkout, and a renewed one has just moved it, so neither renews and no landing loops.

    DECIDED: a landing whose code lags renews itself without asking, because the only answer to
    a refusal is the same command again, which waits on master CI again.

    Raises:
      Renew: its code lags, or git could not say.
    """
    base = f"{ln.merge_sha}^1"
    if ln.opts.await_merge and ln.tools.behind(base) is not False:
        _renew_grading(
            ln, "this landing's code is older than the master it merged into"
        )


def _renew_grading(ln: Landing, why: str) -> NoReturn:
    raise Renew(
        f"{why}. PR #{ln.opts.pr} is merged, so its grading goes on with "
        f"origin/{BRANCH}'s code",
        grading_argv(ln.opts, ln.opts.since or f"{ln.merge_sha}^1"),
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

    The PR may itself hold the code that reads its new list, which this landing then lacks. So
    the landing that merged it goes on once with master's code.

    Raises:
      Renew: the read failed, and this landing's code is older than the merge commit's.
    """
    declared = _classified(
        ln, "declared-tag read", ln.tools.declared_at, ln.merge_sha, ln.opts.primary
    )
    if declared is None:
        why = (
            f"could not read the k8s service list at {ln.merge_sha[:8]} (is this checkout "
            "older than that commit?)"
        )
        if ln.opts.await_merge and ln.tools.behind(ln.merge_sha):
            _renew_grading(ln, why)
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
