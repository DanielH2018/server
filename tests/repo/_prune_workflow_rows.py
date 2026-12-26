"""The `prune-artifacts` workflow deletes old artifact versions under promote's own rules.

Its guard, scopes and checkout are rows here, and so is the `RETRY_FUNCTIONS` helper it holds
equal to promote's. Each row's red half is the real file with that one property broken.
"""

import copy

from _promote_workflow import PROMOTE_REF, REF_GUARD, permission_problems
from _row_table import Census, Subject, tracked
from _workflow_rows import (
    LOAD_RETRY,
    PROMOTE,
    checkouts,
    condition,
    jobs,
    judge,
    load,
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
LOGIN_STEP = "Log in to GHCR"


def prune_row(**kw) -> dict:
    return {
        "files": lambda: tracked(PRUNE),
        "must_find": frozenset({PRUNE}),
        "green": (Subject(PRUNE),),
        **kw,
    }


def _prune(wf: dict) -> dict:
    return jobs(wf).get("prune", {})


def _env(wf: dict) -> dict:
    return wf.get("env") or {}


def _code_lines(step: dict) -> list[str]:
    lines = (line.strip() for line in str(step.get("run", "")).splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def _login_step(wf: dict) -> dict:
    return next((s for s in steps(_prune(wf)) if s.get("name") == LOGIN_STEP), {})


def _set_login(run: str):
    def mutate(wf: dict) -> None:
        _login_step(wf)["run"] = run

    return mutate


def _retry_problems(wf: dict) -> list[str]:
    helper = _env(wf).get("RETRY_FUNCTIONS")
    if not helper:
        return ["RETRY_FUNCTIONS: is not set"]
    if helper != _env(load(PROMOTE)).get("RETRY_FUNCTIONS"):
        return ["RETRY_FUNCTIONS: differs from promote.yml's"]
    return []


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
    Census(
        **prune_row(
            name="prune-retry-helper-equals-promotes",
            reason=(
                "The GHCR login runs through a copy of promote's `RETRY_FUNCTIONS`, held "
                "equal, so a change to the retry window reaches both workflows."
            ),
            offence=judge(_retry_problems),
            red=mutants(
                PRUNE,
                prune_with_a_drifted_retry_helper=lambda wf: wf["env"].update(
                    RETRY_FUNCTIONS=wf["env"]["RETRY_FUNCTIONS"].replace("1 2 3", "1 2")
                ),
                prune_without_the_retry_helper=lambda wf: wf["env"].pop(
                    "RETRY_FUNCTIONS"
                ),
            ),
        )
    ),
    Census(
        **prune_row(
            name="prune-never-runs-docker-login-bare",
            reason=(
                "A bare `docker login` fails the job on one registry blip. The login goes "
                "through `ghcr_login`, which retries."
            ),
            offence=judge(
                lambda wf: [
                    f"{step.get('name')}: runs docker login outside retry"
                    for step in steps(_prune(wf))
                    if any("docker login" in line for line in _code_lines(step))
                ]
            ),
            red=mutants(
                PRUNE,
                prune_with_a_bare_login=_set_login(
                    "docker login ghcr.io --password-stdin"
                ),
            ),
        )
    ),
    Census(
        **prune_row(
            name="prune-login-loads-retry-then-calls-ghcr-login",
            reason=(
                f"The `{LOGIN_STEP}` step is `{LOAD_RETRY}` then `ghcr_login`, in that order "
                "and uncommented: without the load the function does not exist, and "
                "`ghcr_login_once` does not retry."
            ),
            offence=judge(
                lambda wf: (
                    []
                    if _code_lines(_login_step(wf)) == [LOAD_RETRY, "ghcr_login"]
                    else [f"{LOGIN_STEP}: does not run ghcr_login after {LOAD_RETRY}"]
                )
            ),
            red=mutants(
                PRUNE,
                prune_without_loading_retry=_set_login("ghcr_login"),
                prune_calling_the_login_without_retry=_set_login(
                    f"{LOAD_RETRY}\nghcr_login_once"
                ),
                prune_with_the_login_commented_out=_set_login(
                    f"{LOAD_RETRY}\n# ghcr_login"
                ),
                prune_calling_the_login_before_loading=_set_login(
                    f"ghcr_login\n{LOAD_RETRY}"
                ),
            ),
        )
    ),
)
