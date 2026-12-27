"""The guest-side half of the bootstrap drill, `bootstrap-drill-guest-run.sh`, run under bash.

The orchestrator half is test_bootstrap_drill_mode.py. Here the guest script itself runs with
`id`, `systemctl`, `ufw`, `dpkg-query` and `k3s` stubbed, and with its stage and root directories under tmp_path.

Run: uv run pytest tests/staging/test_bootstrap_drill_guest_run.py
"""

import subprocess
import time

import pytest
from _fence_probe import HYPERVISOR
from lib.proc_testing import fake_bin, path_with

GUEST_SCRIPT = HYPERVISOR / "files" / "bootstrap-drill-guest-run.sh"
GUEST_IP = "192.168.140.11"
MARKER = "var/lib/rancher/k3s/server/manifests/coredns.yaml.skip"

GUEST_STUBS = {
    "id": "#!/bin/bash\necho 0\n",
    "systemctl": """\
#!/bin/bash
[[ "$1" == list-unit-files ]] && printf '%s enabled enabled\\n' $UNITS
exit 0
""",
    "ufw": '#!/bin/bash\necho "Status: $UFW"\n',
    "dpkg-query": '#!/bin/bash\n[[ "${@: -1}" == "$MISSING" ]] || printf "install ok installed"\n',
    "k3s": """\
#!/bin/bash
case "$*" in
  *InternalIP*) printf "%s" "$NODE_IP" ;;
  *"get node daniel-box"*) printf "%s" "$READY" ;;
  *"get deployment coredns"*) printf "%s" "$COREDNS" ;;
  *"get pods"*) printf "%s\\n" pod/coredns-1 $PODS ;;
  "secrets-encrypt status")
    printf 'Encryption Status: %s\\nCurrent Rotation Stage: start\\n' "$ENCRYPTION" ;;
esac
""",
}


def guest(tmp_path, *args, **env):
    stage = tmp_path / "stage"
    stage.mkdir(exist_ok=True)
    # Written once: rewriting a stub truncates it under a detached step that may be exec'ing it.
    stubs = tmp_path / "bin"
    if not stubs.is_dir():
        fake_bin(stubs, **GUEST_STUBS)
    defaults = {
        "UNITS": "k3s.service",
        "UFW": "active",
        "MISSING": "",
        "READY": "True",
        "COREDNS": "True",
        "NODE_IP": GUEST_IP,
        "PODS": "",
        "ENCRYPTION": "Enabled",
    }
    return subprocess.run(
        ["bash", str(GUEST_SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": path_with(stubs),
            "BOOTSTRAP_DRILL_STAGE": str(stage),
            "BOOTSTRAP_DRILL_ROOT": str(tmp_path / "root"),
            **defaults,
            **env,
        },
    )


PASSING = {
    "node daniel-box Ready: True",
    "deployment coredns Available: True",
    f"node daniel-box InternalIP: {GUEST_IP}, want {GUEST_IP}",
    "datastore: etcd",
    "bundled addon pods: none",
    "secrets-encrypt: Encryption Status: Enabled;Current Rotation Stage: start",
    "coredns marker: in place",
}


@pytest.mark.parametrize(
    ("env", "gone", "lines"),
    [
        ({}, "", PASSING),
        ({"MISSING": "homelab-updater"}, "", {"homelab-updater: not installed"}),
        (
            {"UNITS": "k3s.service k3s-agent.service"},
            "",
            {"k3s units: k3s.service k3s-agent.service"},
        ),
        ({"READY": "False"}, "", {"node daniel-box Ready: False"}),
        ({"UFW": "inactive"}, "", {"ufw: Status: inactive"}),
        ({"COREDNS": ""}, "", {"deployment coredns Available: no answer"}),
        (
            {"NODE_IP": "10.0.2.15"},
            "",
            {f"node daniel-box InternalIP: 10.0.2.15, want {GUEST_IP}"},
        ),
        (
            {"PODS": "pod/traefik-1 pod/svclb-traefik-2"},
            "",
            {"bundled addon pods: pod/traefik-1 pod/svclb-traefik-2"},
        ),
        (
            {"ENCRYPTION": "Disabled"},
            "",
            {
                "secrets-encrypt: Encryption Status: Disabled;Current Rotation Stage: start"
            },
        ),
        ({}, "var/lib/rancher/k3s/server/db/etcd", {"datastore: no etcd directory"}),
        ({}, MARKER, {"coredns marker: missing"}),
    ],
    ids=[
        "clean",
        "package-missing",
        "second-k3s-unit",
        "node-not-ready",
        "ufw-inactive",
        "coredns-not-available",
        "second-nic-address",
        "bundled-traefik",
        "encryption-disabled",
        "sqlite",
        "marker-missing",
    ],
)
def test_check_fails_and_names_the_part_that_does_not_hold(tmp_path, env, gone, lines):
    # What a started server leaves: the etcd directory and the marker.
    root = tmp_path / "root"
    (root / "var/lib/rancher/k3s/server/db/etcd").mkdir(parents=True)
    (root / MARKER).parent.mkdir(parents=True)
    (root / MARKER).touch()
    if gone:
        path = root / gone
        path.rmdir() if path.is_dir() else path.unlink()
    done = guest(tmp_path, "check", GUEST_IP, **env)
    assert done.returncode == (0 if lines is PASSING else 1), done.stdout
    assert lines <= set(done.stdout.splitlines()), done.stdout


def test_a_detached_steps_exit_code_is_read_back(tmp_path):
    fake_bin(
        tmp_path / "stage" / "run", **{"bootstrap-host.sh": "#!/bin/bash\nexit 3\n"}
    )
    started = guest(tmp_path, "detached", "until4")
    assert started.returncode == 0, started.stderr
    deadline = time.monotonic() + 20
    while not (rc := guest(tmp_path, "rc", "until4").stdout.strip()):
        assert time.monotonic() < deadline, "the detached step wrote no exit code"
        time.sleep(0.1)
    assert rc == "3"
