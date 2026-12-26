"""How the fan-out reads the result of a landing `land.sh` ran: finished, or parked.

`review_land` reads the landing its own pipeline ran, and `resume` and `review_stats` read a
log's verdict, so the rule lives outside them. Every decision here comes from the fields of the
`LAND-RESULT:` line (`docs/deploy/landing/landing.md`, *The `LAND-RESULT:` line*), never from a sentence:
the `next` field where the line has one, which is `land_lib/outcome.py:NEXT`'s row.
"""

import re
from collections.abc import Mapping

from deploy_tools.land_lib.outcome import NEXT, Cause, Next
from dev.fanout_lib.account import AGENT, OWN, Account
from lib.inventory_lists import LANDING_HOST

# Restated from `land_lib.outcome` and `promote_lib.wait`; a batch's unit runs without the
# project's dependencies `wait` imports. `scripts/dev/tests/fanout/test_fanout_land_result.py`
# pins each word to its source.
NEXT_DONE = "done"
NEXT_RERUN = "rerun"
NEXT_FOLLOW_LAND = "follow:land"
REFUSED = "refused"
PROMOTE_HELD = "promote-held"
# The refusals that clear with no act by anyone: the lander's checkout catches up with master, or a
# failed read is made again.
TRANSIENT_CAUSES = frozenset(
    {Cause.CHECKOUT_BEHIND, Cause.MASTER_MOVED, Cause.READ_FAILED}
)
HOLD_OWN = "own"
HOLD_OTHER = "other"
# The verdicts whose `NEXT` row is `done`, for a reader that has a `VERDICT:` line and no
# `LAND-RESULT:` line with a `next` field. `deferred` is finished: a host's updater applies
# its package, and cc-wait ends it with exit 4, not 0.
FINISHED_VERDICTS = frozenset(
    verdict
    for (verdict, cause), action in NEXT.items()
    if cause is None and action == Next.DONE
)

VERDICT_LINE = re.compile(r"(?m)^VERDICT: (\S+).*$")
_VERDICT_DETAIL = re.compile(r"^VERDICT: \S+ \((.*)\)$")
PARKED = "parked:"


def reland_command(pr: str, account: Account = OWN) -> str:
    """The command that lands PR number `pr` again and waits for its verdict.

    The agent user's PR goes through that user's `land.sh` on the landing host, which hands it to
    the lander that holds the approval list. `account` is the batch's, which inside a batch's
    unit is the running user.
    """
    land = f"land.sh --pr {pr} --arm-merge --await-merge --detach && cc-wait land {pr}"
    if account.prefix != AGENT.prefix:
        return land
    return (
        f"ssh {AGENT.login(LANDING_HOST)} "
        f"\"bash -lc 'cd {AGENT.checkout} && ./scripts/deploy_tools/{land}'\""
    )


def last_verdict(text: str) -> tuple[str, str]:
    """The token and the whole of a landing log's last `VERDICT:` line; "" twice for none."""
    matches = list(VERDICT_LINE.finditer(text))
    return (matches[-1].group(1), matches[-1].group(0)) if matches else ("", "")


def finished(result: Mapping[str, str], verdict: str = "") -> bool:
    """Whether the landing left nothing to do: its `next` is `done`.

    A `LAND-RESULT:` line from before land.sh printed `next`, or no line at all, falls back to
    `FINISHED_VERDICTS` over the line's verdict, else over `verdict`.
    """
    if "next" in result:
        return result["next"] == NEXT_DONE
    return (result.get("verdict") or verdict) in FINISHED_VERDICTS


def another_has_it(result: Mapping[str, str]) -> bool:
    """Whether `land.sh` started no landing because another landing of the PR is live."""
    return result.get("next") == NEXT_FOLLOW_LAND


def clears_by_itself(result: Mapping[str, str]) -> bool:
    """Whether `land.sh` refused before the merge for one of `TRANSIENT_CAUSES`."""
    return result.get("verdict") == REFUSED and result.get("cause") in TRANSIENT_CAUSES


def park_line(result: Mapping[str, str], verdict_line: str = "") -> str:
    """The `parked:` line for a landing that waits on something not its own, or "".

    Read from the `LAND-RESULT:` fields alone, so rewording a landing message changes nothing
    here. Three landings park:

    - one that never started, because another landing of the PR is live
      (`land_lib/pr_lock.py`, `next=follow:land`). That landing's verdict is the PR's, and the
      line quotes the command that waits on it;
    - one refused before its merge for a reason a re-run clears (`refused` with
      `next=rerun`: a landing rule of `land_lib/slots.py`, cause `master-moved`,
      `checkout-behind` or `read-failed`), which merged nothing;
    - one that merged and ended `deploy-failed` behind a `DEPLOY_HOLD` whose failed names are
      not this PR's services. A hold that names no failure, or a PR with no service, parks
      too, marked `unattributed` for the root coordinator.

    A hold on this PR's own services does not park: its implementer is resumed.

    Args:
        result: the `LAND-RESULT:` fields, as `land_lib.detach.result_in` returns them.
        verdict_line: the landing's `VERDICT:` line, quoted as the reason of a refusal.
    """
    pr = result.get("pr", "")
    detail = _VERDICT_DETAIL.match(verdict_line)
    if another_has_it(result):
        why = detail.group(1) if detail else f"wait with cc-wait land {pr}"
        return (
            f"{PARKED} another landing has it, so none started; do not re-land ({why})"
        )
    if result.get("verdict") == REFUSED and result.get("next") == NEXT_RERUN:
        why = detail.group(1) if detail else "a landing rule"
        return (
            f"{PARKED} refused before merge ({why}); re-land with {reland_command(pr)}"
        )
    owner = result.get("hold_owner")
    if result.get("cause") != PROMOTE_HELD or owner == HOLD_OWN:
        return ""
    text = (
        f"{PARKED} merged, unverified behind DEPLOY_HOLD {result.get('hold_sha', '-')}; "
        "re-land after cc-wait landing-clear"
    )
    if owner != HOLD_OTHER:
        text += "; unattributed, so the root coordinator triages the hold"
    return text
