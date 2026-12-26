"""The `promote` workflow's timeouts, and the steps that hold the Discord webhook.

`_promote_workflow_rows.py` holds every job's guard, scopes, checkouts and handoff. These rows
hold that the verification timeouts sit inside the wait `decide` makes on a verification in flight, and that
no step holds the webhook beside a token (ADR-0020).

The limits move together. `verify`'s `timeout-minutes` holds the capped derived timeout,
`decide`'s in-flight wait holds `verify`'s and `settle`'s limits plus runner queueing, and the
`promote` job holds that wait inside GitHub's 6-hour job limit. A `verify` its job limit stops
leaves no verdict, and `settle` writes `<T> unverified`, a hold only an operator clears.
"""

from deploy_tools import promotion_window
from _promote_workflow import WEBHOOK, job, promote_row, step_by
from _row_table import Census
from _workflow_rows import PROMOTE, judge, mutants, steps
from deploy_tools.promote_lib import verify_promotion

# Runner queueing between a run's jobs, which `decide`'s in-flight wait also covers.
RUNNER_QUEUE_S = 10 * 60
# The tokens a step that holds the Discord webhook must not.
TOKENS = ("secrets.PROMOTE_TOKEN", "github.token", "secrets.GITHUB_TOKEN")
# GitHub stops a job on a hosted runner after 6 hours.
HOSTED_JOB_LIMIT_MINUTES = 360


def _minutes(wf: dict, name: str) -> int:
    return job(wf, name).get("timeout-minutes", 0)


def _webhook_steps(wf: dict) -> list[dict]:
    return [s for s in steps(job(wf, "promote")) if WEBHOOK in s.get("env", {})]


def _webhook_token_problems(wf: dict) -> list[str]:
    return [
        f"promote: the step {step.get('name')!r} holds the webhook and a token"
        for step in _webhook_steps(wf)
        if any(token in str(step.get("env")) for token in TOKENS)
    ]


def _timeout_problems(wf: dict) -> list[str]:
    verify, settle, promote = (
        _minutes(wf, name) * 60 for name in ("verify", "settle", "promote")
    )
    wait = verify_promotion.IN_FLIGHT_WAIT_S
    capped = promotion_window.VERIFY_CAP_S + verify_promotion.POLL_S
    links = {
        "verify: its limit cannot hold the capped derived timeout": capped < verify,
        "verify and settle can outlast decide's in-flight wait": (
            verify + settle + RUNNER_QUEUE_S <= wait
        ),
        "promote: its limit cannot hold decide's in-flight wait": wait < promote,
        "promote: its limit exceeds GitHub's 6-hour job limit": (
            promote <= HOSTED_JOB_LIMIT_MINUTES * 60
        ),
    }
    return [problem for problem, holds in links.items() if not holds]


def _set_minutes(name: str, minutes: int):
    def mutate(wf: dict) -> None:
        wf["jobs"][name]["timeout-minutes"] = minutes

    return mutate


def _suspended_post(wf: dict) -> dict:
    return _webhook_steps(wf)[0]


PROMOTE_VERIFY_ROWS = (
    Census(
        **promote_row(
            name="promote-webhook-and-write-token-never-share-a-step",
            reason=(
                "No code that posts can write DEPLOY_HOLD, and no code that writes it can "
                "read the webhook. The scan covers every step that holds the webhook, so it "
                "catches a token added to the post step and a webhook added to the step that "
                "holds a token."
            ),
            offence=judge(_webhook_token_problems),
            red=mutants(
                PROMOTE,
                the_suspended_post_holds_PROMOTE_TOKEN=lambda wf: _suspended_post(wf)[
                    "env"
                ].update(GH_TOKEN="${{ secrets.PROMOTE_TOKEN }}"),
                Decide_holds_the_webhook=lambda wf: step_by(wf, "promote", id="decide")[
                    "env"
                ].update({WEBHOOK: "${{ secrets.DEPLOY_DISCORD_WEBHOOK }}"}),
            ),
        )
    ),
    Census(
        **promote_row(
            name="promote-verify-timeout-holds-the-capped-derived-timeout",
            reason=(
                "Four limits form one chain, which the module docstring explains: the capped "
                "derived timeout, `verify`'s limit, `decide`'s in-flight wait, the `promote` "
                "job's limit."
            ),
            offence=judge(_timeout_problems),
            red=mutants(
                PROMOTE,
                a_verify_limit_below_the_capped_timeout=_set_minutes("verify", 25),
                a_verify_that_outlasts_decides_wait=_set_minutes("verify", 346),
                a_promote_job_shorter_than_the_wait=_set_minutes("promote", 15),
                a_promote_job_past_githubs_job_limit=_set_minutes("promote", 361),
            ),
        )
    ),
)
