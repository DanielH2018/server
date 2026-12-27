"""The `prune-artifacts` workflow deletes old artifact versions under promote's own rules.

Its guard, scopes and checkout are rows here. Each row's red half is the real file with that one
property broken.
"""

import copy

from _promote_workflow import PROMOTE_REF, REF_GUARD, permission_problems
from _row_table import Census, Subject, tracked
from _workflow_rows import (
    checkouts,
    condition,
    jobs,
    judge,
    mutants,
    runs,
    steps,
)

PRUNE = ".github/workflows/prune-artifacts.yml"
PERMISSIONS = {
    "prune": {"contents": "read", "packages": "write"},
    "report": {"contents": "read", "issues": "write", "actions": "read"},
}
CONCURRENCY = {"group": "prune", "cancel-in-progress": False}
PRUNE_COMMAND = "promote.py prune"


def prune_row(**kw) -> dict:
    return {
        "files": lambda: tracked(PRUNE),
        "must_find": frozenset({PRUNE}),
        "green": (Subject(PRUNE),),
        **kw,
    }


def _prune(wf: dict) -> dict:
    return jobs(wf).get("prune", {})


def _run_problems(wf: dict) -> list[str]:
    found = []
    if REF_GUARD not in condition(_prune(wf)):
        found.append(f"its `if` lacks the master-ref guard {REF_GUARD}")
    if _prune(wf).get("concurrency") != CONCURRENCY:
        found.append(f"its concurrency is {_prune(wf).get('concurrency')}")
    return found


def _checkout_problems(wf: dict) -> list[str]:
    if not any(PRUNE_COMMAND in runs(s) for s in steps(_prune(wf))):
        return [f"runs no `{PRUNE_COMMAND}`"]
    found = checkouts(_prune(wf))
    args = (found[0].get("with") or {}) if len(found) == 1 else {}
    if args.get("ref") != PROMOTE_REF or args.get("fetch-depth") != 0:
        return [f"does not check out {PROMOTE_REF} with fetch-depth: 0"]
    return []


PRUNE_ROWS = (
    Census(
        **prune_row(
            name="prune-runs-only-on-master",
            reason=(
                "A dispatch can name any ref, and the job deletes artifact versions with a "
                "packages-write token, so it runs only from master's copy of the file. In the "
                "`promote` group a pending prune could evict a promotion, so it has its own."
            ),
            offence=judge(_run_problems),
            red=mutants(
                PRUNE,
                prune_without_the_ref_check=lambda wf: wf["jobs"]["prune"].update(
                    {"if": "true"}
                ),
                prune_in_the_promote_group=lambda wf: wf["jobs"]["prune"][
                    "concurrency"
                ].update(group="promote"),
            ),
        )
    ),
    Census(
        **prune_row(
            name="prune-holds-only-its-permissions",
            reason=(
                "The prune job deletes package versions and holds no other write scope, and "
                "that token never reaches the job that writes issues. A third job would run "
                "with no row holding its guard."
            ),
            offence=judge(lambda wf: permission_problems(wf, PERMISSIONS)),
            red=mutants(
                PRUNE,
                prune_with_a_wider_permission=lambda wf: wf["jobs"]["prune"][
                    "permissions"
                ].update({"id-token": "write"}),
                a_report_that_can_delete=lambda wf: wf["jobs"]["report"][
                    "permissions"
                ].update({"packages": "write"}),
                a_workflow_level_grant=lambda wf: wf.update(
                    permissions={"contents": "read"}
                ),
                an_extra_job=lambda wf: wf["jobs"].update(
                    extra=copy.deepcopy(wf["jobs"]["prune"])
                ),
            ),
        )
    ),
    Census(
        **prune_row(
            name="prune-checks-out-the-workflows-commit-in-full",
            reason=(
                "The job runs `promote.py prune` from the workflow's own commit, and reads "
                "the full history."
            ),
            offence=judge(_checkout_problems),
            red=mutants(
                PRUNE,
                prune_with_a_shallow_checkout=lambda wf: checkouts(wf["jobs"]["prune"])[
                    0
                ]["with"].update({"fetch-depth": 1}),
                prune_without_the_command=lambda wf: wf["jobs"]["prune"].update(
                    steps=checkouts(wf["jobs"]["prune"])
                ),
            ),
        )
    ),
)
