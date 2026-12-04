"""The `fanout-headroom` source cc-wait reads, driven through the real placement gates.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_headroom_probe.py
"""

import json
import os
from urllib.error import URLError

import pytest

from dev.fanout_lib import headroom_probe, launch_lock
from dev.fanout_lib.launch_gates import MAX_LANDINGS_IN_FLIGHT
from dev.findings_lib.issue_model import Issue, IssueState
from dev.fanout_lib.manifest import Batch, Manifest, save
from dev.fanout_lib.place import main as place_main
from lib.wait_reading import Reading
from _fanout_fakes import HOST_KEY, fake_tools, ok

GIB = 1024**3


def _reply(cap_gib: int) -> str:
    """A host read with 1 byte used under a `cap_gib` cap on both planes, signing verifiably."""
    cap = cap_gib * GIB
    return f"1\n{cap}\n1\n{cap}\n0\n33554432\n{HOST_KEY}\n"


ROOMY = _reply(12)
# Under one 2 GiB reservation, so placement has no headroom here.
TIGHT = _reply(1)
# Room for one reservation, but less than ROOMY, so unpinned placement prefers the other host.
SMALLER = _reply(6)


def _tools(box: str, server: str, **kwargs):
    tools, _run = fake_tools(
        answers={"daniel-box": ok(box), "daniel-server": ok(server)},
        issues=[
            Issue(1, "one", IssueState.OPEN, body="body", labels=frozenset({"claude"}))
        ],
        **kwargs,
    )
    return tools


def _box_at_its_cap(root):
    """Six uncleaned batches on daniel-box; with no unit state read back, each counts as running."""
    earlier = [
        Batch(f"{n}", "daniel-box", "/w", "b", "u", [n], "t")
        for n in (91, 92, 93, 94, 95, 96)
    ]
    save(Manifest("20260101T000010Z", "o", earlier), root=root)


def _server_at_its_cap(root):
    """Six uncleaned batches on daniel-server."""
    earlier = [
        Batch(f"{n}", "daniel-server", "/w", "b", "u", [n], "t")
        for n in (81, 82, 83, 84, 85, 86)
    ]
    save(Manifest("20260101T000020Z", "o", earlier), root=root)


def test_roomy_hosts_with_no_live_batches_is_room(tmp_path):
    reading = headroom_probe.read(_tools(ROOMY, ROOMY), 1, None, tmp_path)
    assert reading.state == headroom_probe.State.ROOM
    assert "would place on" in reading.detail


def test_no_memory_headroom_on_either_host_is_full(tmp_path):
    reading = headroom_probe.read(_tools(TIGHT, TIGHT), 1, None, tmp_path)
    assert reading.state == headroom_probe.State.FULL
    assert reading.detail.startswith("no headroom for batch 1")


def test_the_roomiest_host_at_its_batch_cap_falls_back_to_the_next_host(tmp_path):
    """The wait ends `room` on the host launch will use, not on one launch then refuses."""
    _box_at_its_cap(tmp_path)
    reading = headroom_probe.read(_tools(ROOMY, SMALLER), 1, None, tmp_path)
    assert reading == Reading(
        headroom_probe.State.ROOM, "1 batch(es) would place on daniel-server"
    )


def test_every_host_with_memory_at_its_batch_cap_is_full(tmp_path):
    _box_at_its_cap(tmp_path)
    _server_at_its_cap(tmp_path)
    reading = headroom_probe.read(_tools(ROOMY, SMALLER), 1, None, tmp_path)
    assert reading.state == headroom_probe.State.FULL
    assert "daniel-box already holds 6 live batch(es)" in reading.detail
    assert "daniel-server already holds 6 live batch(es)" in reading.detail


def test_a_launch_pinned_to_the_host_with_a_free_slot_is_room(tmp_path):
    _box_at_its_cap(tmp_path)
    reading = headroom_probe.read(_tools(ROOMY, SMALLER), 1, "daniel-server", tmp_path)
    assert reading == Reading(
        headroom_probe.State.ROOM, "1 batch(es) would place on daniel-server"
    )


def test_no_host_signing_verifiably_ends_the_wait_no_signing_host(tmp_path):
    tools = _tools(ROOMY, ROOMY, signing_keys=frozenset())
    reading = headroom_probe.read(tools, 1, None, tmp_path)
    assert reading.state == headroom_probe.State.NO_SIGNING_HOST
    assert "signs commits GitHub verifies" in reading.detail


def test_no_readable_host_is_a_failed_read_not_full(tmp_path):
    tools, _run = fake_tools()  # Every host answers ssh's 255.
    with pytest.raises(headroom_probe.Unreadable, match="headroom read failed"):
        headroom_probe.read(tools, 1, None, tmp_path)


@pytest.mark.parametrize(
    ("box", "server", "at_cap", "state", "launch_exit"),
    [
        (ROOMY, ROOMY, (), "room", 0),
        (TIGHT, TIGHT, (), "full", 3),
        (ROOMY, SMALLER, ("box",), "room", 0),
        (ROOMY, SMALLER, ("box", "server"), "full", 3),
    ],
    ids=["room", "no-memory", "fallback-past-the-cap", "every-host-at-cap"],
)
def test_the_wait_agrees_with_what_launch_does(
    tmp_path, box, server, at_cap, state, launch_exit
):
    """`room` and a placing launch, `full` and launch's exit 3, on the same hosts and manifests."""
    if "box" in at_cap:
        _box_at_its_cap(tmp_path)
    if "server" in at_cap:
        _server_at_its_cap(tmp_path)
    assert headroom_probe.read(_tools(box, server), 1, None, tmp_path).state == state
    argv = ["launch", "--batch", "1", "--manifest-root", str(tmp_path)]
    assert place_main(argv, _tools(box, server)) == launch_exit


def test_a_wait_right_after_a_launch_fills_the_last_slot_reads_full(tmp_path):
    """The launch that takes daniel-box's last slot leaves the next wait `full`."""
    earlier = [
        Batch(f"{n}", "daniel-box", "/w", "b", "u", [n], "t")
        for n in (91, 92, 93, 94, 95)
    ]
    save(Manifest("20260101T000010Z", "o", earlier), root=tmp_path)
    _server_at_its_cap(tmp_path)
    issues = [
        Issue(
            n, f"issue {n}", IssueState.OPEN, body="body", labels=frozenset({"claude"})
        )
        for n in (1, 2)
    ]

    def tools():
        return fake_tools(
            answers={"daniel-box": ok(ROOMY), "daniel-server": ok(SMALLER)},
            issues=issues,
        )[0]

    before = headroom_probe.read(tools(), 1, "daniel-box", tmp_path)
    assert before == Reading(
        headroom_probe.State.ROOM, "1 batch(es) would place on daniel-box"
    )
    root = ["--manifest-root", str(tmp_path)]
    assert place_main(["launch", "--batch", "1", *root], tools()) == 0

    after = headroom_probe.read(tools(), 1, "daniel-box", tmp_path)
    assert after.state == headroom_probe.State.FULL
    assert "daniel-box already holds 6 live batch(es) (1 in run" in after.detail
    assert place_main(["launch", "--batch", "2", *root], tools()) == 3


def test_a_wait_reads_full_while_a_launch_holds_the_lock(tmp_path):
    with launch_lock.held(tmp_path, lambda: "20260101T000010Z"):
        during = headroom_probe.read(_tools(ROOMY, ROOMY), 1, None, tmp_path)
    assert during == Reading(
        headroom_probe.State.FULL,
        f"launch lock held by pid {os.getpid()} (run 20260101T000010Z)",
    )
    after = headroom_probe.read(_tools(ROOMY, ROOMY), 1, None, tmp_path)
    assert after.state == headroom_probe.State.ROOM


def test_a_deep_landing_queue_reads_full_until_it_drains(tmp_path):
    """The wait a landing-queue refusal names ends only when that refusal would not repeat."""
    deep = headroom_probe.read(
        _tools(ROOMY, ROOMY, landings=MAX_LANDINGS_IN_FLIGHT + 1), 1, None, tmp_path
    )
    assert deep.state == headroom_probe.State.FULL
    assert f"{MAX_LANDINGS_IN_FLIGHT + 1} landings are in flight" in deep.detail
    drained = headroom_probe.read(
        _tools(ROOMY, ROOMY, landings=MAX_LANDINGS_IN_FLIGHT), 1, None, tmp_path
    )
    assert drained.state == headroom_probe.State.ROOM


def test_a_landing_count_that_cannot_be_read_reads_full_naming_the_read(tmp_path):
    unread = headroom_probe.read(
        _tools(ROOMY, ROOMY, landings=URLError("connection refused")), 1, None, tmp_path
    )
    assert unread.state == headroom_probe.State.FULL
    assert "could not read how many landings are in flight" in unread.detail
    assert "connection refused" in unread.detail


def test_cc_wait_reads_afresh_for_every_wait(capsys):
    """A `remote` source's reading is replayed to the next wait with the same arguments.

    That next wait is the orchestrator's own, started just after it launched into the `room`
    the replayed reading reports, so it must take its own reading.
    """
    assert headroom_probe.main(["--describe"]) == 0
    assert not json.loads(capsys.readouterr().out).get("remote")


def test_the_declared_states_keep_cc_wait_s_contract():
    codes = set(headroom_probe.TERMINAL.values())
    assert not {2, 75} & codes
    assert any(code != 0 for code in codes)
    assert headroom_probe.State.FULL not in headroom_probe.TERMINAL
