"""A running batch stalled over its MemoryHigh, as the Changes view shows it."""

from deploy_ui_lib.deploy_ui_changes import BatchRow

from test_deploy_ui_changes import BRANCH, HOST_REPLY
from test_deploy_ui_changes import make_app  # noqa: F401 (the fixture, found by name)


def test_a_batch_stalled_over_its_memory_high_needs_an_action_is_flagged(request):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Changes
    gib = 1024**3
    stalled = HOST_REPLY.replace(
        "--- stderr",
        f"MemoryCurrent={int(4.78 * gib)}\nMemoryHigh={4 * gib}\n"
        f"MemoryMax={6 * gib}\nMemoryPressureFull=97.31\n--- stderr",
    )
    build = request.getfixturevalue("make_app")
    (row,) = build(reply=stalled).change_view.changes()["changes"]
    assert (row["stage"], row["state"], row["needs_action"]) == (
        "review",
        "throttled",
        True,
    )
    assert "4.78 GiB over its MemoryHigh of 4.00 GiB" in row["waits_on"]


def test_a_running_batch_under_its_memory_high_needs_nothing_is_clean(request):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Changes
    build = request.getfixturevalue("make_app")
    (row,) = build().change_view.changes()["changes"]
    assert (row["state"], row["needs_action"]) == ("review", False)


def test_a_board_from_a_lagging_checkout_reads_as_not_throttled_is_clean():
    raw = {
        "batch": "1",
        "host": "daniel-box",
        "branch": BRANCH,
        "state": "running",
        "running": True,
    }
    assert BatchRow.parse(raw).throttled == ""
