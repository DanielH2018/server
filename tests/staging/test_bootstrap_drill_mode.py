"""The drill orchestrator's bootstrap drill mode (`--rehearse-bootstrap`), run under bash against stubs.

The orchestrator half asserts the properties the mode promises on every run:

- the guest is destroyed and its disk deleted on EVERY exit path, and nothing is `virsh define`d;
- the weekly drill's evidence is untouched: no stamp and no textfile verdict;
- nothing is shipped into the guest until the egress fence has been measured, and then only the
  guest-side script and the mask list: no cluster token and no R2 credential.

`virsh`, `qemu-img`, `ssh`, `git`, `logger` and the repo's python are stubbed; the python stub
writes a small rendered tree in place of the real renderer. The guest-side script has its own
tests in test_bootstrap_drill_guest_run.py.

Run: uv run pytest tests/staging/test_bootstrap_drill_mode.py
"""

import os
import subprocess
import tarfile

import pytest
from _fence_probe import (
    CHECK_LIB,
    ENTRYPOINT,
    HYPERVISOR,
    ROLE_CHECK_LIB,
    rendered_orchestrator,
)
from lib.proc_testing import fake_bin

GUEST_SCRIPT = HYPERVISOR / "files" / "bootstrap-drill-guest-run.sh"
SHA = "c0ffee" * 6 + "abcd"
# The guest-side subcommands, in the order the orchestrator runs them.
STEPS = ["prepare", "until4", "deviate", "bootstrap", "start", "check"]

VIRSH = """\
#!/bin/bash
echo "virsh $*" >>"$EVENTS"
case "$3" in
  domstate) [[ -e "$T/running" ]] && echo running || exit 1 ;;
  net-info) [[ -e "$T/network" ]] && echo "Active:         yes" || echo "Active:         no" ;;
  net-start) [[ ! -e "$T/network" ]] || exit 1; touch "$T/network" ;;
  net-destroy) rm -f "$T/network" ;;
  create) [[ -e "$T/network" ]] || exit 1; touch "$T/running" ;;
  destroy) rm -f "$T/running" ;;
esac
exit 0
"""
QEMU_IMG = """\
#!/bin/bash
[[ "$1" == convert ]] && touch "${@: -1}"
exit 0
"""
RENDER = """\
#!/bin/bash
echo "render $2" >>"$EVENTS"
out="${@: -1}"
if [[ "$2" == host ]]; then
  u="$out/hosts/daniel-box/root/usr/lib/systemd/system"
  mkdir -p "$u/k3s.service.d" "$u/timers.target.wants" "$u/multi-user.target.wants"
  touch "$u/k3s.service.d/50-homelab.conf" "$u/homelab-reconcile.service" \\
    "$u/homelab-secrets.service" "$u/coredns-host.service" "$u/homelab-builder.service" \\
    "$u/homelab-builder.timer" "$u/worktree-holders.socket" "$u/claude-triage@.service" \\
    "$u/timers.target.wants/homelab-builder.timer" "$u/timers.target.wants/homelab-updater.timer" \\
    "$u/multi-user.target.wants/coredns-host.service"
else
  u="$out/packages/homelab-updater/root/usr/lib/systemd/system"
  mkdir -p "$u" && touch "$u/homelab-updater.service" "$u/homelab-updater.timer"
fi
"""
MASKS = [
    "claude-triage@.service",
    "homelab-builder.service",
    "homelab-builder.timer",
    "homelab-updater.service",
    "homelab-updater.timer",
    "worktree-holders.socket",
]
GIT = '#!/bin/bash\necho "$SHA"\n'
# Records each syslog line, so a test can read which tag the run logged under.
LOGGER = '#!/bin/bash\necho "logger $*" >>"$EVENTS"\n'
SSH = """\
#!/bin/bash
args="$*"
case "$args" in
  true) exit 0 ;;
  *"tee /usr/local/bin/bootstrap-drill-guest-run"*)
    cat >/dev/null; echo "ssh ship" >>"$EVENTS"; exit 0 ;;
  *"tar -C /var/tmp/bootstrap-drill"*)
    cat >"$T/staged.tar"; echo "ssh stage" >>"$EVENTS"; exit 0 ;;
esac
read -ra sub <<<"${args##*bootstrap-drill-guest-run }"
step="${sub[0]}"
[[ "$step" == detached ]] && step="${sub[1]}"
if [[ -n "$CRASH_AT" && "$step" == "$CRASH_AT" && "${sub[0]}" != rc && "${sub[0]}" != out ]]; then
  rm -f "$T/running"
  [[ "${sub[0]}" == detached ]] || exit 255
fi
case "${sub[0]}" in
  detached)
    echo "step ${sub[*]:1}" >>"$EVENTS"; exit 0 ;;
  rc)
    [[ "${sub[1]}" == "$CRASH_AT" ]] && exit 255
    [[ "${sub[1]}" == "$FAIL_AT" ]] && echo 1 || echo 0
    exit 0 ;;
  out) echo "${sub[1]}: last line"; exit 0 ;;
  state) echo "the guest's state"; exit 0 ;;
esac
echo "step ${sub[*]}" >>"$EVENTS"
[[ "${sub[0]}" == "$FAIL_AT" ]] && { echo "node daniel-box Ready: no answer"; exit 1; }
[[ "${sub[0]}" == check ]] && echo "node daniel-box Ready: True"
exit 0
"""

DRIVER = """\
#!/usr/bin/env bash
source "$ORCH" "$@"
export PATH="$STUBS:$PATH"
trap teardown EXIT
LOG_DIR="$T/evidence"; mkdir -p "$LOG_DIR"
NAME=etcd-drill DISK="$T/disk.qcow2" WORK="" STAMP_DIR="$T/stamp" LOCK="$T/lock"
XML="$T/xml" BASE_IMAGE="$T/base" SEED="$T/seed" GUEST_HOSTKEY_PUB="$T/hostkey.pub" IDENTITY="$T/id"
S3_ENV="$T/absent-s3.env" AGENT_ENV="$T/absent-agent.env"
BD_GUEST_SCRIPT="$GUEST_SCRIPT" BD_STEP_DEADLINE=5 BD_READY_DEADLINE="${READY_DEADLINE:-1}" RH_POLL=0.1
for f in "$XML" "$BASE_IMAGE" "$SEED" "$GUEST_HOSTKEY_PUB" "$IDENTITY"; do echo x >"$f"; done
ssh_argv() { printf '%s\\n' "$STUBS/guest-ssh"; }
fence_check() { echo fence >>"$EVENTS"; [[ -z "$LEAK" ]] || fail "egress fence BROKEN: PRODVIP answered"; }
rehearse_bootstrap
"""


class Run:
    """One orchestrator run: its exit status and everything the stubs recorded."""

    def __init__(self, tmp_path, done: subprocess.CompletedProcess[str]):
        self.t = tmp_path
        self.done = done

    @property
    def events(self):
        path = self.t / "events"
        return path.read_text().splitlines() if path.exists() else []

    @property
    def steps(self):
        return [e.split()[1] for e in self.events if e.startswith("step ")]

    def evidence(self, name):
        return (self.t / "evidence" / name).read_text()


def assert_cleaned_up(r):
    """The exit-path guarantee: no guest, no disk, no running network and nothing defined."""
    assert not (r.t / "disk.qcow2").exists(), "the guest's disk outlived the run"
    assert not (r.t / "running").exists(), "the guest was left running"
    assert not (r.t / "network").exists(), "the staging network was left running"
    created = any(" create " in e for e in r.events)
    destroyed = any(" destroy " in e for e in r.events)
    assert destroyed or not created, "a created guest was never destroyed"
    assert not any(" define " in e for e in r.events), "the run defined a domain"


def assert_drill_evidence_untouched(r):
    assert not (r.t / "stamp").exists(), "the mode wrote the weekly drill's stamp"
    assert not list((r.t / "textfile").iterdir()), "the mode wrote a textfile verdict"


KNOBS = ("fail_at", "leak", "crash_at", "ready_deadline")


def run(tmp_path, **knobs):
    assert set(knobs) <= set(KNOBS), knobs
    body = rendered_orchestrator()
    assert CHECK_LIB in body, "the harness's substitution is gone"
    assert body.rstrip().endswith(ENTRYPOINT)
    textfile = tmp_path / "textfile"
    textfile.mkdir()
    sourceable = (
        body.replace(CHECK_LIB, str(ROLE_CHECK_LIB)).rstrip().rsplit(ENTRYPOINT, 1)[0]
    )
    (tmp_path / "orch.sh").write_text(f'export TEXTFILE_DIR="{textfile}"\n{sourceable}')
    (tmp_path / "driver.sh").write_text(DRIVER)
    stubs = fake_bin(
        tmp_path / "bin",
        virsh=VIRSH,
        git=GIT,
        logger=LOGGER,
        **{"qemu-img": QEMU_IMG, "guest-ssh": SSH},
    )
    repo = tmp_path / "repo"
    fake_bin(repo / ".venv" / "bin", python=RENDER)
    done = subprocess.run(
        [
            "bash",
            str(tmp_path / "driver.sh"),
            "--rehearse-bootstrap",
            "--repo",
            str(repo),
        ],
        env={
            **os.environ,
            "ORCH": str(tmp_path / "orch.sh"),
            "STUBS": str(stubs),
            "T": str(tmp_path),
            "EVENTS": str(tmp_path / "events"),
            "GUEST_SCRIPT": str(GUEST_SCRIPT),
            "SHA": SHA,
            **{k.upper(): knobs.get(k, "") for k in KNOBS},
        },
        capture_output=True,
        text=True,
        timeout=120,
    )
    return Run(tmp_path, done)


def test_a_passing_drill_runs_every_step_after_the_fence_and_touches_no_drill_evidence(
    tmp_path,
):
    r = run(tmp_path)
    assert r.done.returncode == 0, r.done.stdout + r.done.stderr
    assert r.steps == STEPS
    events = r.events
    assert events.index("render host") < events.index("fence")
    assert (
        events.index("fence")
        < events.index("ssh ship")
        < events.index("ssh stage")
        < events.index(f"step prepare {SHA}")
    )
    assert "step deviate 192.168.140.11 192.168.140.1" in events
    assert "step check 192.168.140.11" in events
    assert "Ready: True" in r.evidence("bootstrap-verdict.txt")
    logged = [e for e in events if e.startswith("logger ")]
    assert any("-t etcd-drill-bootstrap-drill status=up" in e for e in logged), logged
    assert not any("-t etcd-restore-drill-vm" in e for e in logged), logged
    assert_cleaned_up(r)
    assert_drill_evidence_untouched(r)
    with tarfile.open(r.t / "staged.tar") as staged:
        assert sorted(staged.getnames()) == [".", "./masks"]
        member = staged.extractfile("./masks")
        assert member is not None
        masks = member.read().decode().split()
    assert masks == MASKS


@pytest.mark.parametrize("fail_at", STEPS)
def test_a_failing_step_tears_the_guest_down_and_leaves_the_drill_evidence_alone(
    tmp_path, fail_at
):
    r = run(tmp_path, fail_at=fail_at)
    assert r.done.returncode == 1
    at = STEPS.index(fail_at)
    assert r.steps[: at + 1] == STEPS[: at + 1]
    assert not set(r.steps) & set(STEPS[at + 1 :])
    assert r.evidence("bootstrap-state.txt").strip() == "the guest's state"
    assert_cleaned_up(r)
    assert_drill_evidence_untouched(r)


def test_a_fence_leak_ships_nothing_into_the_guest(tmp_path):
    r = run(tmp_path, leak="PRODVIP")
    assert r.done.returncode == 1
    assert "ssh ship" not in r.events and r.steps == []
    assert_cleaned_up(r)
    assert_drill_evidence_untouched(r)


@pytest.mark.parametrize(
    ("crash_at", "message"),
    [
        ("bootstrap", "the guest exited during bootstrap"),
        ("check", "the guest exited during the check"),
    ],
)
def test_a_guest_that_exits_mid_run_fails_and_its_disk_is_still_deleted(
    tmp_path, crash_at, message
):
    r = run(tmp_path, crash_at=crash_at, ready_deadline="30")
    assert r.done.returncode == 1
    assert message in r.done.stdout
    assert not (r.t / "disk.qcow2").exists(), "the guest's disk outlived the run"
    assert not any(" define " in e for e in r.events)
    assert_drill_evidence_untouched(r)
