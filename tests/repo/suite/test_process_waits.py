"""`_process_waits.wait_for_exit` is a wait, so both verdicts need a proof."""

import os
import signal
import subprocess
import sys

from _process_waits import wait_for_exit


def test_a_live_process_is_not_reported_before_the_deadline() -> None:
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert wait_for_exit(proc.pid, timeout=0.2) is False
    finally:
        proc.kill()
        proc.wait()


def test_a_reaped_group_leader_whose_member_survives_counts_as_exited() -> None:
    """The #5093 race, staged: reap a session leader while its child is still alive.

    The child holds the leader's number as its PGID/SID, so `pidfd_open` on that number
    raises EINVAL rather than ESRCH. `test_terminate_kills_the_pid` hit this when the
    `spawn_logged` reaper thread reaped `sh` before its SIGTERMed `sleep` was reaped.
    """
    leader = subprocess.Popen(
        ["sh", "-c", "sleep 30 & echo $!"],
        stdout=subprocess.PIPE,
        start_new_session=True,
        text=True,
    )
    assert leader.stdout is not None
    member = int(leader.stdout.readline())
    leader.wait()
    leader.stdout.close()
    try:
        assert os.getpgid(member) == leader.pid, "the member left the leader's group"
        assert wait_for_exit(leader.pid, timeout=60) is True
    finally:
        os.kill(member, signal.SIGKILL)
