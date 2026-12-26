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


def _at_its_cap(root, host: str) -> None:
    """Six uncleaned batches on `host`; with no unit state read back, each counts as running."""
    earlier = [
        Batch(f"{host}-{n}", host, "/w", "b", "u", [n], "t") for n in range(91, 97)
    ]
    save(Manifest(f"20260101T000010Z-{host}", "o", earlier), root=root)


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
        (ROOMY, SMALLER, ("daniel-box",), "room", 0),
        (ROOMY, SMALLER, ("daniel-box", "daniel-server"), "full", 3),
    ],
    ids=["room", "no-memory", "fallback-past-the-cap", "every-host-at-cap"],
)
def test_the_wait_agrees_with_what_launch_does(
    tmp_path, box, server, at_cap, state, launch_exit
):
    """`room` and a placing launch, `full` and launch's exit 3, on the same hosts and manifests."""
    for host in at_cap:
        _at_its_cap(tmp_path, host)
    assert headroom_probe.read(_tools(box, server), 1, None, tmp_path).state == state
    argv = ["launch", "--batch", "1", "--manifest-root", str(tmp_path)]
    assert place_main(argv, _tools(box, server)) == launch_exit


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
    """A `remote` source's reading is replayed to the next wait with the same arguments,
    which is the orchestrator's own, just after it launched into the `room` it replays."""
    assert headroom_probe.main(["--describe"]) == 0
    assert not json.loads(capsys.readouterr().out).get("remote")
