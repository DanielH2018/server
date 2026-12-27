"""The dispatch of a run for a newer green commit, which `settle` and `reconcile` share.

Both jobs check out nothing, so the dispatch is the workflow env's `dispatch_newer_green`
function, which each job's dispatch step loads and calls with the commit it settled: `settle`
after it applies T's verdict, `reconcile` after it moves `last-good` for a lost settle.
Each test runs a step's own `run:` under the fakes of `test_promote_settle.py`.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_dispatch.py
"""

import pytest
from test_promote_settle import T, _run, _step
from test_promote_settle import jobs as jobs

# settle and reconcile: the dispatch of a run for a newer green commit

NEWER, OLDER = "b" * 40, "c" * 40
DISPATCH = (
    f"gh workflow run promote.yml -R DanielH2018/server --ref master -f sha={NEWER}"
)
DISPATCH_STEP = "Dispatch a run for a newer green commit"
# The job token is the one `actions: write` reaches, since `gh` prefers GH_TOKEN; the `sha` input
# sends the run through render's CI re-check.
DISPATCH_TOKEN = "${{ github.token }}"
# Each job that dispatches, with the env var its step passes as the settled commit.
DISPATCHERS = {"settle": "TARGET", "reconcile": "COMMIT"}


@pytest.mark.parametrize("name", DISPATCHERS)
def test_the_dispatch_step_sends_the_job_token(jobs, name):
    assert _step(jobs[name], DISPATCH_STEP)["env"]["GH_TOKEN"] == DISPATCH_TOKEN


def _dispatch(tmp_path, jobs, name: str, green: list[str], **env: str):
    script = _step(jobs[name], DISPATCH_STEP)["run"]
    settled = {DISPATCHERS[name]: T}
    result, calls = _run(
        tmp_path, script, FAKE_GREEN="\n".join(green), **settled, **env
    )
    return result, [call for call in calls if not call.startswith("gh api")]


@pytest.mark.parametrize("name", DISPATCHERS)
def test_a_green_commit_newer_than_t_dispatches_promote_for_it(tmp_path, jobs, name):
    result, calls = _dispatch(tmp_path, jobs, name, [NEWER, T, OLDER])
    assert result.returncode == 0, result.stderr
    assert calls == [DISPATCH]


@pytest.mark.parametrize("name", DISPATCHERS)
@pytest.mark.parametrize(
    "green",
    [[T, OLDER], [NEWER, OLDER]],
    ids=["t-is-newest", "t-outside-the-list"],
)
def test_no_newer_green_commit_does_not_dispatch(tmp_path, jobs, green, name):
    result, calls = _dispatch(tmp_path, jobs, name, green)
    assert result.returncode == 0, result.stderr
    assert calls == []


@pytest.mark.parametrize("name", DISPATCHERS)
@pytest.mark.parametrize(
    "green, env",
    [([NEWER, T], {"FAKE_GH_FAIL": "api"}), ([], {})],
    ids=["failed-read", "empty-list"],
)
def test_an_unreadable_run_list_fails_and_does_not_dispatch(
    tmp_path, jobs, green, env, name
):
    result, calls = _dispatch(tmp_path, jobs, name, green, **env)
    assert result.returncode != 0
    assert calls == []
