"""ssh connection reuse: a master that outlives the polls, and the lifted budget.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_ssh_reuse.py
"""

from dev.fanout_lib import headroom_probe, wait_probe
from lib.ssh import MUX_PERSIST_S


def test_the_master_connection_outlives_every_host_reading_poll():
    intervals = [p.describe()["interval_s"] for p in (wait_probe, headroom_probe)]
    assert intervals and all(i < MUX_PERSIST_S for i in intervals), intervals
