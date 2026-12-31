"""A merge whose promotion stopped before its CI passed ends with the dispatch that promotes it.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_stopped_promotion.py
"""

import pytest

from _land_fakes import MERGE_SHA, Fakes
from deploy_tools.land_lib.stopped_promotion import CI_WAIT_STEP
from lib.repo_paths import REPO

STOPPED = {"id": 7, "conclusion": "failure", "head_sha": MERGE_SHA}


def test_a_promotion_that_stopped_before_ci_passed_names_its_dispatch(land_run):
    fakes = Fakes(
        promote_run=STOPPED,
        promote_failed_steps=[CI_WAIT_STEP],
        ci_passed={MERGE_SHA: True},
    )
    rc, out, _, calls, logline = land_run([], fakes)
    verdict = out.rstrip().splitlines()[-1]
    assert rc == 75 and verdict.startswith("VERDICT: deferred")
    assert (
        f"promote.yml -R DanielH2018/server --ref master -f sha={MERGE_SHA}`" in verdict
    )
    assert "cause=promote-stopped" in logline and "next=dispatch-and-rerun" in out
    assert "land_wait" not in [c[0] for c in calls]


@pytest.mark.parametrize(
    "facts",
    [
        {"promote_run": {**STOPPED, "conclusion": None}},
        {"promote_failed_steps": ["Scan the bundle for secrets"]},
        {"ci_passed": {MERGE_SHA: False}},
        {"is_ancestor_of": {MERGE_SHA: 1}},
        {"promote_run": ValueError("not JSON")},
    ],
    ids=["running", "another-step", "ci-still-red", "an-older-run", "unreadable"],
)
def test_any_other_newest_run_leaves_the_landing_waiting(land_run, facts):
    stopped = {
        "promote_run": STOPPED,
        "promote_failed_steps": [CI_WAIT_STEP],
        "ci_passed": {MERGE_SHA: True},
    }
    _, _, _, calls, _ = land_run([], Fakes(**{**stopped, **facts}))
    assert "land_wait" in [c[0] for c in calls]


def test_the_ci_wait_step_has_that_name_in_the_workflow():
    workflow = (REPO / ".github/workflows/promote.yml").read_text(encoding="utf-8")
    assert f"- name: {CI_WAIT_STEP}\n" in workflow
