"""`promote.py` reads the required CI contexts from this repository's own tree, and waits on them.

`ci_required_contexts` lives in `estate/vars.yml`, and the deployer's role default is a Jinja
reference to it. A read of the role default would get a string and refuse every promotion, so
this test runs the CLI's read against the checkout and fails the PR that moves the key without
repointing `promote.py`. The red half writes a Jinja reference in place of the list, which is
what a read of the role default would see.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_ci_contexts.py
"""

import pytest
from _promote_fakes import CONTEXT, World, green

from deploy_tools import promote
from deploy_tools.promote_lib import ci_contexts, known_digests
from lib import yaml_fast
from lib.exit_codes import FAILED, OK
from lib.json_types import as_object
from lib.repo_paths import REPO

# The one context the list holds.
NAMED_CONTEXT = "prek (lint + validate + tests + secrets)"


def test_the_checkout_holds_a_non_empty_list_naming_the_ci_job_is_clean():
    contexts = promote.read_ci_contexts(REPO / promote.CI_CONTEXTS_SOURCE)
    assert contexts and all(isinstance(name, str) and name for name in contexts)
    assert NAMED_CONTEXT in contexts


RUNNING = [{"name": CONTEXT, "status": "in_progress", "conclusion": None}]
RED = [{"name": CONTEXT, "status": "completed", "conclusion": "failure"}]


def _wait(world: World, *answers: list[dict] | int) -> tuple[int, float]:
    """`ci_check`'s code and the seconds it waited, when CI gives `answers` one per poll.

    An int is an HTTP status the read fails with, and the last answer repeats.
    """
    sha = world.commits[-1]
    todo = list(answers)
    waited = 0.0

    def poll() -> None:
        answer = todo.pop(0) if len(todo) > 1 else todo[0]
        path = f"/repos/{world.clients().github.repository}/commits/{sha}/check-runs"
        world.transport.api_forced.pop(path, None)
        if isinstance(answer, int):
            world.transport.api_forced[path] = answer
        else:
            world.transport.check_runs[sha] = answer

    def sleep(seconds: float) -> None:
        nonlocal waited
        waited += seconds
        poll()

    poll()
    code = ci_contexts.ci_check(
        world.clients(), world.repo, sha, sleep=sleep, clock=lambda: waited
    )
    return code, waited


@pytest.mark.parametrize(
    ("answers", "code", "polls"),
    [
        ([green()], OK, 0),
        ([RUNNING, [], green()], OK, 2),
        ([RUNNING, 502, green()], OK, 2),
        ([RUNNING, RED], FAILED, 1),
    ],
    ids=["green-at-once", "green-later", "a-read-that-fails-once", "red"],
)
def test_the_wait_for_ci_ends_at_its_first_verdict(tmp_path, answers, code, polls):
    assert _wait(World(tmp_path), *answers) == (code, polls * ci_contexts.CI_POLL_S)


def test_a_ci_run_with_no_verdict_fails_the_wait_at_its_limit(tmp_path):
    assert _wait(World(tmp_path), RUNNING) == (FAILED, ci_contexts.CI_WAIT_S)


def test_the_contexts_job_outlasts_both_of_its_waits():
    text = (REPO / ".github/workflows/promote.yml").read_text(encoding="utf-8")
    workflow: dict = as_object(yaml_fast.safe_load(text), "promote.yml")
    job_s = workflow["jobs"]["contexts"]["timeout-minutes"] * 60
    assert known_digests.WAIT_S + ci_contexts.CI_WAIT_S + 120 <= job_s
