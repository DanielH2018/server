"""`land.sh --clear-deploy-hold`: land the fix for a failed deploy, and clear the hold it left.

The flag says that this PR is the fix. Everything else is checked here:

1. **The cluster is back.** DEPLOY_HOLD reads `<commit> failed=<names>`. `prod` names the digest
   `last-good` names. Flux has applied that digest to the root Kustomization and to each failed
   name, and each reads Ready. A failed name that the cluster no longer lists is gone with the
   reset. A name that still fails on `last-good` has a cause outside the commit.
2. **The fix is tested.** The merge loop merges the PR only at a head whose CI is green, and
   `clear` runs only once master CI is green on the merge commit.
3. **The fix goes in first and alone.** The landing forms no batch, and the hold bars every other
   PR that changes what Flux applies until `clear`. `clear` waits until `sha-<merge>` is
   published, because `decide` promotes the newest commit that is published and green: a run that
   starts before then would deploy the failed commit again.

Any other hold refuses the landing and stays the operator's: `unverified`, `stateful=`,
`suspended-changed=`, a commit alone, and a word that someone set.

docs/deploy/flux-deploy-plane.md, *Clearing a hold*, is the operator's view.
"""

import re
import subprocess

from deploy_tools import forge_state
from deploy_tools.artifact_retention import LAST_GOOD_TAG, PROD_TAG
from deploy_tools.await_ci import promote_command
from deploy_tools.land_lib.hold_reads import Applied
from deploy_tools.land_lib.landing import BRANCH, Landing
from deploy_tools.land_lib.outcome import say
from deploy_tools.land_lib.pin_reads import Unreadable
from deploy_tools.promote_lib.wait import HOLD_PUBLISH_WAIT_S, ROOT

_CLEARABLE = re.compile(
    r"(?P<commit>[0-9a-f]{40}) failed=(?P<names>[a-z0-9-]+(?:,[a-z0-9-]+)*)", re.ASCII
)
_PUBLISH_POLL_S = 15
_REPO = ("-R", "DanielH2018/server")
_OPERATOR = "the operator clears it; docs/deploy/flux-deploy-plane.md, *Clearing a hold*, says how"
_WRITE_ERRORS = (subprocess.SubprocessError, OSError)


def _judge(ln: Landing) -> tuple[str, str]:
    """`(held commit, why this landing may not clear the hold or "")`, read live.

    Raises:
        Unreadable: a read failed, so nothing says the hold may be cleared.
    """
    name = forge_state.HOLD_VARIABLE
    hold = forge_state.parse_hold(ln.tools.flux.pins.hold())
    if hold.clear:
        return "", f"{name} reads `{forge_state.NO_HOLD}`, so there is no hold to clear"
    match = _CLEARABLE.fullmatch(hold.value or "")
    if match is None:
        return (
            "",
            f"{name} reads {hold.value!r}, which is no `<commit> failed=<names>` hold; {_OPERATOR}",
        )
    commit = match["commit"]
    reads = ln.tools.flux.holds
    prod, last_good = reads.digest(PROD_TAG), reads.digest(LAST_GOOD_TAG)
    if prod is None or prod != last_good:
        return (
            commit,
            f"`{PROD_TAG}` does not name what `{LAST_GOOD_TAG}` names, so the failed deploy is "
            f"not undone; {_OPERATOR}",
        )
    listed = reads.kustomizations()
    if ROOT not in listed:
        return commit, f"the cluster lists no Kustomization `{ROOT}`; {_OPERATOR}"
    names = [ROOT, *match["names"].split(",")]
    behind = [n for n in names if n in listed and listed[n] != Applied(prod, True)]
    if behind:
        return (
            commit,
            f"{', '.join(dict.fromkeys(behind))} is not Ready on `{LAST_GOOD_TAG}`. Flux may "
            f"still be putting it back, so re-run the same command in a few minutes. If it stays "
            f"so, the cause is outside the failed commit, and {_OPERATOR}",
        )
    return commit, ""


def refuse(ln: Landing) -> None:
    """End the landing, merging nothing, unless the hold that stands is one it may clear."""
    try:
        _, problem = _judge(ln)
    except Unreadable as exc:
        problem = f"a read failed, so nothing says the hold may be cleared: {exc}"
    if problem:
        ln.die(f"{problem}. This landing merged nothing", 1)


def _unpublished(ln: Landing) -> str:
    """Wait up to `HOLD_PUBLISH_WAIT_S` for `sha-<merge>`: why it is not there, or ""."""
    tag, until = f"sha-{ln.merge_sha}", ln.tools.clock() + HOLD_PUBLISH_WAIT_S
    say(f"waiting until {tag[:12]} is published, then clearing the hold")
    while True:
        why = f"{tag[:12]} is not published"
        try:
            if ln.tools.flux.holds.digest(tag):
                return ""
        except Unreadable as exc:
            why = f"a read failed: {exc}"
        if ln.tools.clock() >= until:
            return why
        ln.tools.sleep(_PUBLISH_POLL_S)


def _why_not(ln: Landing) -> tuple[str, str]:
    """`(held commit, why the hold stays or "")`, now that the fix is merged and green."""
    if unpublished := _unpublished(ln):
        return "", unpublished
    try:
        commit, problem = _judge(ln)
    except Unreadable as exc:
        return "", f"a read failed: {exc}"
    if problem:
        return commit, problem
    older = ln.git("merge-base", "--is-ancestor", commit, ln.merge_sha)
    if commit == ln.merge_sha or older.returncode != 0:
        return (
            commit,
            f"PR #{ln.opts.pr} did not merge after the failed commit {commit[:12]}",
        )
    return commit, ""


def clear(ln: Landing) -> None:
    """Clear the hold and dispatch the fix's promotion, and leave what happened on the verdict.

    The dispatch is needed because the merge commit's own `promote` run may have read the hold
    already. A hold that stays ends the landing `promote-held`, and the same command goes on from
    there.
    """
    name = forge_state.HOLD_VARIABLE
    commit, problem = _why_not(ln)
    if problem:
        ln.hold_note = f"did not clear {name}: {problem}"
        say(ln.hold_note)
        return
    try:
        ln.tools.gh("variable", "set", name, "--body", forge_state.NO_HOLD, *_REPO)
    except _WRITE_ERRORS as exc:
        ln.hold_note = f"did not clear {name}, because the write failed: {exc}"
        say(ln.hold_note)
        return
    ln.hold_note = (
        f"cleared the {name} of {commit[:12]}: the cluster was back on `{LAST_GOOD_TAG}`, and "
        f"PR #{ln.opts.pr} is merged and green as the fix. Tell the operator"
    )
    try:
        ln.tools.gh(
            *("workflow", "run", "promote.yml", *_REPO, "--ref", BRANCH),
            *("-f", f"sha={ln.merge_sha}"),
        )
    except _WRITE_ERRORS as exc:
        ln.hold_note += (
            f". Its promotion could not be dispatched ({exc}), so run "
            f"{promote_command(ln.merge_sha)}"
        )
    say(ln.hold_note)
