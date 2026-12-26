"""The drill orchestrator touches the guests only while it holds the drill's lock.

The whole rendered script runs under bash with a stub `virsh` that reports every guest as running,
so any teardown shows up as a `destroy`, tagged with whether the lock was held at that moment.

Run: uv run pytest tests/staging/test_etcd_drill_lock.py
"""

import fcntl
import os
import re

import pytest

from _fence_probe import CHECK_LIB, ROLE_CHECK_LIB, rendered_orchestrator
from lib.proc_testing import fake_bin, run

VIRSH = """\
#!/bin/bash
case "$3" in
  domstate) echo running ;;
  destroy)
    if flock -n "$T/lock" true; then held=unlocked; else held=locked; fi
    echo "destroy $4 $held" >>"$T/destroys" ;;
esac
"""
# The real one needs the deploy user's group.
INSTALL = '#!/bin/bash\nmkdir -p "${@: -1}"\n'


def run_drill(tmp_path, *args):
    body = rendered_orchestrator().replace(CHECK_LIB, str(ROLE_CHECK_LIB))
    # Every path below is absent or under tmp_path, so the run can reach no real guest or disk.
    for name in ("LOCK", "LOG_ROOT", "DISK", "AGENT_DISK", "XML"):
        body, count = re.subn(
            rf"^{name}=.*$", f'{name}="{tmp_path}/{name.lower()}"', body, flags=re.M
        )
        assert count == 1, name
    (tmp_path / "drill.sh").write_text(body)
    (tmp_path / "disk").write_text("the running drill's disk")
    stubs = fake_bin(
        tmp_path / "bin", virsh=VIRSH, install=INSTALL, logger="#!/bin/sh\n"
    )
    done = run(
        ["bash", str(tmp_path / "drill.sh"), *args],
        env={
            **os.environ,
            "T": str(tmp_path),
            "TEXTFILE_DIR": str(tmp_path),
            # The leak guard sets this; empty lets a failed drill take its second reading.
            "HOMELAB_RECHECK": "",
            "HOMELAB_RECHECK_S": "0",
        },
        stub_bin=stubs,
    )
    destroys = tmp_path / "destroys"
    return done, destroys.read_text().splitlines() if destroys.exists() else []


@pytest.mark.parametrize(
    "args", [(), ("--rehearse-bootstrap", "--repo", "/nonexistent")]
)
def test_a_run_that_cannot_take_the_lock_leaves_the_holders_guests_alone(
    tmp_path, args
):
    with (tmp_path / "lock").open("w") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        done, destroys = run_drill(tmp_path, *args)
    assert "another run holds" in done.stdout, done.stderr
    assert destroys == []
    assert (tmp_path / "disk").exists()


def test_a_failed_drill_tears_down_only_while_it_holds_the_lock(tmp_path):
    """The absent guest definition fails the drill and then its second reading, both locked."""
    done, destroys = run_drill(tmp_path)
    log = next((tmp_path / "log_root").glob("*/orchestrator.log")).read_text()
    assert "guest definition" in log, done.stderr
    # Two guests, torn down by each of the two readings.
    assert len(destroys) == 4, destroys
    assert all(line.endswith(" locked") for line in destroys), destroys
    assert not (tmp_path / "disk").exists()
