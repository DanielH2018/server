"""The drill orchestrator's own path: its lock, and the verdict it writes for the drill's exit code.

The whole rendered script runs under bash with a stub `virsh` that reports every guest as running,
so any teardown shows up as a `destroy`, tagged with whether the lock was held at that moment.
The stub refuses a guest while the staging network is down, as libvirt does.

Run: uv run pytest tests/staging/test_etcd_drill_lock.py
"""

import fcntl
import hashlib
import os
import re
import tarfile

import pytest

from _fence_probe import CHECK_LIB, ENTRYPOINT, ROLE_CHECK_LIB, rendered_orchestrator
from _host_packages import installed_check_list
from lib.proc_testing import fake_bin, run, write_exec

VIRSH = """\
#!/bin/bash
case "$3" in
  domstate) echo running ;;
  net-info) [[ -e "$T/network" ]] && echo "Active:         yes" || echo "Active:         no" ;;
  net-start) [[ ! -e "$T/network" ]] || exit 1; touch "$T/network" ;;
  net-destroy) rm -f "$T/network" ;;
  create) [[ -e "$T/network" ]] ;;
  destroy)
    if flock -n "$T/lock" true; then held=unlocked; else held=locked; fi
    echo "destroy $4 $held" >>"$T/destroys" ;;
  domifaddr) echo "vnet0 52:54:00:00:00:01 ipv4 192.168.140.57/24" ;;
esac
"""
# The real one, without the deploy user's group.
INSTALL = """\
#!/bin/bash
args=()
while (( $# )); do
  if [[ "$1" == -g ]]; then shift 2; else args+=("$1"); shift; fi
done
exec /usr/bin/install "${args[@]}"
"""
# The k3s release: its checksum file and its binary.
CURL = """\
#!/bin/bash
echo "${@: -1}" >>"$T/downloads"
case "${@: -1}" in
  */sha256sum-amd64.txt) cat "$T/checksums" ;;
  */k3s) while [[ "$1" != -o ]]; do shift; done; printf new-k3s >"$2" ;;
esac
"""
# The guests: the exit code can be read only once the drill was started detached.
SSH = """\
#!/bin/bash
case "$*" in
  *"tar -C"*) cat >>"$T/staged" ;;
  *"etcd-drill-guest-run --detached"*) touch "$T/started" ;;
  *"cat /var/tmp/etcd-drill.rc"*) [[ -e "$T/started" ]] && cat "$T/rc" ;;
esac
exit 0
"""
# What a full drill reads before it builds a guest.
INPUTS = (
    "XML AGENT_XML BASE_IMAGE SEED GUEST_HOSTKEY_PUB IDENTITY S3_ENV AGENT_ENV "
    "GUEST_RUN_SCRIPT"
).split()


def run_drill(tmp_path, *args):
    body = rendered_orchestrator().replace(CHECK_LIB, str(ROLE_CHECK_LIB))
    # Every path below is absent or under tmp_path, so the run can reach no real guest or disk.
    for name in ("LOCK", "LOG_ROOT", "DISK", "AGENT_DISK", "STAMP_DIR", *INPUTS):
        body, count = re.subn(
            rf"^{name}=.*$", f'{name}="{tmp_path}/{name.lower()}"', body, flags=re.M
        )
        assert count == 1, name
    # The fence leg has its own tests.
    head, _, _ = body.rpartition(ENTRYPOINT)
    (tmp_path / "drill.sh").write_text(f"{head}fence_check() {{ :; }}\n{ENTRYPOINT}\n")
    (tmp_path / "disk").write_text("the running drill's disk")
    stubs = fake_bin(
        tmp_path / "bin",
        virsh=VIRSH,
        install=INSTALL,
        ssh=SSH,
        curl=CURL,
        **dict.fromkeys(("logger", "sleep", "k3s", "qemu-img"), "#!/bin/sh\n"),
    )
    done = run(
        # sudo's umask on the hosts, which is tighter than the unit's.
        ["bash", "-c", 'umask 027; exec bash "$@"', "_", tmp_path / "drill.sh", *args],
        env={
            **os.environ,
            "T": str(tmp_path),
            "TEXTFILE_DIR": str(tmp_path),
            "CHECK_LIST": installed_check_list(tmp_path),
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
    (tmp_path / "network").touch()
    with (tmp_path / "lock").open("w") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        done, destroys = run_drill(tmp_path, *args)
    assert "another run holds" in done.stdout, done.stderr
    assert destroys == []
    assert (tmp_path / "network").exists()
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


@pytest.mark.parametrize(("rc", "success"), [("0", "1"), ("1", "0")])
def test_the_drills_exit_code_decides_its_verdict_and_its_success_stamp(
    tmp_path, rc, success
):
    for name in INPUTS:
        write_exec(tmp_path / name.lower(), "K3S_TOKEN=token\nPORT=6443\n")
    (tmp_path / "rc").write_text(rc)
    # A run that died leaves the network up, and libvirt refuses to start it twice.
    (tmp_path / "network").touch()
    done, _ = run_drill(tmp_path)
    prom = (tmp_path / "etcd-restore-drill-vm.prom").read_text()
    log = next((tmp_path / "log_root").glob("*/orchestrator.log")).read_text()
    verdict = re.search(r"^homelab_check_success\{.*\} (\d)$", prom, re.M)
    assert verdict and verdict[1] == success, done.stderr + log
    assert (tmp_path / "stamp_dir" / "last-success-full").exists() is (rc == "0"), log
    assert ("FAILED (exit 1)" in log) is (rc == "1"), log
    assert not (tmp_path / "network").exists(), "the staging network was left running"


def _trial(tmp_path, checksum: str, rc: str):
    for name in INPUTS:
        write_exec(tmp_path / name.lower(), "K3S_TOKEN=token\nPORT=6443\n")
    (tmp_path / "rc").write_text(rc)
    (tmp_path / "checksums").write_text(f"{'0' * 64}  k3s-arm64\n{checksum}  k3s\n")
    return run_drill(tmp_path, "--k3s-version", "v1.38.0+k3s1")[0]


@pytest.mark.parametrize("rc", ["0", "1"])
def test_a_version_trial_ships_the_release_and_leaves_the_weekly_evidence_alone(
    tmp_path, rc
):
    done = _trial(tmp_path, hashlib.sha256(b"new-k3s").hexdigest(), rc)
    assert done.returncode == int(rc), done.stderr
    downloads = (tmp_path / "downloads").read_text().splitlines()
    assert downloads and all("/v1.38.0%2Bk3s1/" in url for url in downloads)
    assert (tmp_path / "staged").read_bytes().count(b"new-k3s") == 2, "one per guest"
    assert not (tmp_path / "stamp_dir").exists()
    assert not list(tmp_path.glob("*.prom"))
    assert not (tmp_path / "network").exists()


def test_staging_under_sudo_leaves_the_guests_system_directories_open_to_its_login(
    tmp_path,
):
    """The tars are unpacked onto `/` with their modes, and sshd reads the login's key as it."""
    _trial(tmp_path, hashlib.sha256(b"new-k3s").hexdigest(), "0")
    # Two archives in one file, one per guest.
    with tarfile.open(tmp_path / "staged", ignore_zeros=True) as staged:
        modes = [
            (m.name, oct(m.mode))
            for m in staged
            if m.name
            in {".", "./usr", "./usr/local", "./usr/local/bin", "./etc", "./var"}
        ]
    assert [name for name, _ in modes].count(".") == 2
    assert {mode for _, mode in modes} == {"0o755"}, modes


def test_a_release_that_differs_from_its_checksum_reaches_no_guest(tmp_path):
    done = _trial(tmp_path, "f" * 64, "0")
    log = next((tmp_path / "log_root").glob("*/orchestrator.log")).read_text()
    assert done.returncode == 1 and "does not match its release's checksum" in log
    assert not (tmp_path / "staged").exists()
