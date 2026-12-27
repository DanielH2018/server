"""Landing's shared helpers: how it ends, how it reads the PR, and git.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_landing.py
"""

import json
import subprocess

import pytest

from _land_fakes import MERGE_SHA, Fakes
from deploy_tools.land_lib import classify
from deploy_tools.land_lib.outcome import Cause, Outcome


@pytest.mark.parametrize(
    ("printed", "named"),
    [
        ("<html>", "unparseable gh output"),
        ('{"headRefOid": ["not", "a", "sha"]}', "headRefOid: expected a string"),
    ],
    ids=["an-auth-prompt-or-a-proxy-error-page", "a-field-of-the-wrong-type"],
)
def test_view_dies_when_gh_answers_with_something_that_is_not_a_pr(
    landing, printed, named
):
    ln, _ = landing()
    ln.tools.gh_json = lambda *a, **k: json.loads(printed)
    with pytest.raises(Outcome) as exc:
        ln.view("headRefOid")
    assert exc.value.rc == 1 and named in exc.value.error


def test_view_asks_rest_when_rest_carries_every_field_and_gh_pr_view_otherwise(landing):
    ln, _ = landing(
        Fakes(
            gh_views={
                "state,headRefOid": {"state": "OPEN", "headRefOid": "abc"},
                "state,title": {"state": "OPEN", "title": "A title"},
            }
        )
    )
    asked = []
    answer = ln.tools.gh_json
    ln.tools.gh_json = lambda *a, **k: asked.append(a[:2]) or answer(*a, **k)

    ln.view("state,headRefOid")
    ln.view("state,title")
    # `gh pr view` spends GraphQL quota, which the merge wait's poll must not.
    assert asked == [("api", "repos/{owner}/{repo}/pulls/999"), ("pr", "view")]


def test_fetch_branch_retries_a_failed_fetch(landing):
    ln, calls = landing(Fakes(fetch_rc=[1, 0]))
    ln.fetch_branch()
    fetches = [c for c in calls if c[0] == "git" and c[1][0] == "fetch"]
    assert len(fetches) == 2
    assert [c for c in calls if c[0] == "sleep"] == [("sleep", (5,), {})]


def test_a_fetch_that_keeps_failing_names_gits_message_on_one_line(landing):
    ln, _ = landing()
    said = "fatal: unable to access 'https://github.com/':\n  Could not resolve host\n"
    ln.tools.git = lambda *a, **k: subprocess.CompletedProcess(a, 128, "", said)
    with pytest.raises(Outcome) as exc:
        ln.fetch_branch("refs/pull/999/head")
    assert exc.value.error == (
        "could not fetch origin/master in 3 attempts: fatal: unable to access "
        "'https://github.com/': Could not resolve host"
    )
    assert exc.value.cause == Cause.READ_FAILED


def test_a_fetch_that_fails_after_the_merge_names_the_merge(landing):
    ln, _ = landing(Fakes(fetch_rc=[1]))
    with pytest.raises(Outcome) as exc:
        classify.resolve(ln)
    assert exc.value.cause is None, "a rerun would read as nothing merged"
    assert (exc.value.rc, exc.value.verdict) == (1, "refused")
    assert f"merged as {MERGE_SHA[:8]}, deploy not followed" in exc.value.detail
    assert "re-run land.sh --pr 999" in exc.value.detail
