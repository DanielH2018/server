"""ssh connection reuse: a master that outlives the polls, and the lifted budget.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_ssh_reuse.py
"""

from dev.findings_lib.issue_model import Issue, IssueState
from dev.fanout_lib.place import main
from dev.fanout_lib import headroom_probe, wait_probe
from lib.ssh import MUX_PERSIST_S
from _fanout_fakes import HOST_KEY, fake_tools, ok

HEADROOM = f"1\n12884901888\n1\n12884901888\n0\n33554432\n{HOST_KEY}\n"
ISSUES = [
    Issue(
        n, f"issue {n}", IssueState.OPEN, body=f"body {n}", labels=frozenset({"claude"})
    )
    for n in (1, 2, 3, 4)
]


def test_the_master_connection_outlives_every_host_reading_poll():
    intervals = [p.describe()["interval_s"] for p in (wait_probe, headroom_probe)]
    assert intervals and all(i < MUX_PERSIST_S for i in intervals), intervals


def test_a_multiplexed_run_places_four_batches_on_one_remote_host(tmp_path):
    """The twin of `test_four_batches_pinned_to_one_host_is_refused_before_any_launch`."""
    tools, run = fake_tools(
        answers={"daniel-server": ok(HEADROOM)}, issues=ISSUES, multiplexed=True
    )
    argv = ["launch", "--host", "daniel-server", "--manifest-root", str(tmp_path)]
    for n in (1, 2, 3, 4):
        argv += ["--batch", str(n)]
    assert main(argv, tools) == 0
    assert sum("worktree add" in c[1] for c in run.host_calls) == 4
