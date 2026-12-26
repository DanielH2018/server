"""A merged landing whose soak failed, and the later soak that settles it."""

import pytest
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.outcome import Cause, Ending, Next, Verdict

from test_deploy_ui_changes import NOW, _left_app, _records
from test_deploy_ui_changes import make_app  # noqa: F401 (the fixture, found by name)
from test_deploy_ui_states import _landing

SOAK_FAILED = Ending(Cause.SOAK_FAILED, ("tft-assistant",), Next.OPERATOR)
# A landing of PR 76 merges then, and ends when its soak fails.
SOAK_MERGED, SOAK_ENDED = NOW - 900, NOW - 600


def _soak_failed(tmp_path) -> None:
    entered = [(State.MERGED, SOAK_MERGED), (State.PROMOTING, SOAK_ENDED)]
    _landing(_records(tmp_path), "76", "daniel-box", entered).end(
        Verdict.DEPLOY_FAILED, SOAK_FAILED
    )


def test_a_merged_failed_soak_clears_once_last_good_passes_its_merge_is_clean(
    tmp_path, request
):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    build = request.getfixturevalue("make_app")
    _soak_failed(tmp_path)
    app = _left_app(build, {"76": "MERGED"}, 0, last_good_ago=300)
    rows = {r["pr"]: r for r in app.change_view.changes()["changes"]}
    assert not rows["76"]["needs_action"] and "soak passed" in rows["76"]["waits_on"]


@pytest.mark.parametrize(
    ("green", "last_good_ago", "held"),
    [
        (((300, 200),), None, False),
        (((300, 200),), 1200, False),
        ((), 300, True),
    ],
    ids=["prod-alone", "last-good-before-the-merge", "hold-still-stands"],
)
def test_a_merged_failed_soak_keeps_its_flag_until_last_good_passes_its_merge_is_flagged(
    tmp_path, request, green, last_good_ago, held
):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    # fact: hosts/components/deploy-ui/CLAUDE.md#Rules for editing the daemon and the page
    build = request.getfixturevalue("make_app")
    _soak_failed(tmp_path)
    app = _left_app(
        build,
        {"76": "MERGED"},
        0,
        green,
        last_good_ago=last_good_ago,
        held=held,
    )
    rows = {r["pr"]: r for r in app.change_view.changes()["changes"]}
    assert rows["76"]["needs_action"]
