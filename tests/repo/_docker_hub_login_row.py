"""The census row holding that a CI job drops the runner's Docker Hub login before it pulls."""

import re

from _row_table import Census, Subject, tracked
from _workflow_rows import Workflow, jobs, judge, mutants, parsed, runs, steps

DRILL = ".github/workflows/flux-deletion-drill.yml"
IMAGE_LEG = ".github/workflows/image-leg.yml"
_LOGOUT = re.compile(r"(?:^|\s)docker logout(?:\s*$|\s+#)")
# The commands a step runs itself, then the repo scripts and pytest marker that pull inside.
_PULL = re.compile(
    r"docker (?:run|pull|create|build|buildx|compose)\b"
    r"|kind create cluster\b"
    r"|container/build-image\.sh\b"
    r"|ci_images\.py (?:push|build)\b"
    r"|pytest\b.*\s-m image\b"
)


def _first_pull(job: dict) -> tuple[str, bool] | None:
    """The first line of `job` that pulls, and whether a `docker logout` always ran before it.

    A logout in an earlier step counts only when that step has no `if:`, because a skipped step
    leaves the login in place.
    """
    dropped = False
    for step in steps(job):
        in_step = dropped
        for line in runs(step).splitlines():
            if line.lstrip().startswith("#"):
                continue
            if _PULL.search(line):
                return line.strip(), in_step
            in_step = in_step or bool(_LOGOUT.search(line))
        dropped = dropped or (in_step and "if" not in step)
    return None


def _login_problems(wf: Workflow) -> list[str]:
    return [
        f"job {name} pulls with the runner's Docker Hub login: {pull[0]}"
        for name, job in jobs(wf).items()
        if (pull := _first_pull(job)) and not pull[1]
    ]


def _edit_runs(wf: Workflow, find: str, replace: str) -> None:
    for job in jobs(wf).values():
        for step in steps(job):
            if "run" in step:
                step["run"] = step["run"].replace(find, replace)


def _logout_after_the_pull(wf: Workflow) -> None:
    _edit_runs(wf, "docker logout", "true")
    jobs(wf)["image-leg"]["steps"].append({"run": "docker logout"})


def _skippable_logout(wf: Workflow) -> None:
    for step in steps(jobs(wf)["image-leg"]):
        if "docker logout" in runs(step):
            step["if"] = "github.event_name == 'workflow_dispatch'"


DOCKER_HUB_LOGIN_IS_DROPPED = Census(
    name="ci-drops-the-docker-hub-login-before-a-pull",
    reason=(
        "GitHub's hosted runners ship with a Docker Hub login. On 2026-12-16 Docker Hub refused "
        "it, which failed a required check and stopped every promotion (#12174). Run `docker "
        "logout` before a job's first pull, so the pull is anonymous. The rule covers a pull "
        "from any registry, because most image names come from a pin file, and the logout "
        "leaves a GHCR login alone. A new script that pulls inside itself is unseen until "
        "`_PULL` names it."
    ),
    files=lambda: tracked(".github/workflows/*.yml"),
    offence=judge(_login_problems),
    count=lambda s: sum(1 for job in jobs(parsed(s)).values() if _first_pull(job)),
    min_matches=12,
    red=(
        *mutants(
            DRILL,
            no_logout=lambda wf: _edit_runs(wf, "docker logout", "true"),
            a_commented_logout=lambda wf: _edit_runs(
                wf, "docker logout", "# docker logout"
            ),
            a_logout_of_another_registry=lambda wf: _edit_runs(
                wf, "docker logout", "docker logout ghcr.io"
            ),
        ),
        *mutants(
            IMAGE_LEG,
            a_logout_after_the_pull=_logout_after_the_pull,
            a_logout_a_condition_can_skip=_skippable_logout,
        ),
    ),
    green=(Subject(DRILL), Subject(IMAGE_LEG)),
    must_find=frozenset(
        f".github/workflows/{name}.yml"
        for name in (
            "bootstrap-drill",
            "ci",
            "flux-deletion-drill",
            "host-test-image",
            "image-leg",
            "image-smoke",
            "promote",
            "pytest-sweep",
        )
    ),
)
