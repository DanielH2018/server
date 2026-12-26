"""The drill orchestrator's SUC rehearsal mode (`--rehearse-suc`, H6.1b2), run under bash against stubs.

Three properties are asserted, because a rehearsal that fails any of them is worse than none:

- the guest is destroyed and its disk deleted on EVERY exit path, and nothing is ever `virsh define`d;
- the monthly drill's evidence is untouched: no stamp and no textfile verdict;
- nothing is staged into the guest until the egress fence has been measured, and then only the
  bundle: no cluster token and no R2 credential.

`virsh`, `qemu-img`, `ssh` and `logger` are stubbed. The helper (`suc_rehearsal.py`) and the
orchestrator's own control flow run unmodified. The rendered tree and the snapshots are fixtures
(tests/_suc_bundle.py), because the `system-upgrade` role lands in a parallel PR.

Run: uv run pytest tests/staging/test_suc_rehearsal_mode.py
"""

import json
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
from _drill_mode import (
    LOGGER,
    QEMU_IMG,
    VIRSH,
    Run,
    assert_cleaned_up,
    assert_drill_evidence_untouched,
)
from _helpers import REPO
from _suc_bundle import (
    DIGEST,
    TARGET,
    plan_without,
    red_snapshot,
    snapshot,
    write_rendered,
)
from lib.proc_testing import fake_bin

FILES = HYPERVISOR / "files"
# The guest-side subcommands, in the order the orchestrator runs them.
STEPS = ["k3s", "flux-cli", "base", "publish"]

SSH = """\
#!/bin/bash
args="$*"
sub=""
[[ "$args" == *suc-rehearsal-guest-run\\ * ]] && sub="${args##*suc-rehearsal-guest-run }" && sub="${sub%% *}"
case "$args" in
  true) exit 0 ;;
  *"tee /usr/local/bin/suc-rehearsal-guest-run"*) cat >/dev/null; echo "ssh ship" >>"$EVENTS"; exit 0 ;;
  *"tar -C /var/tmp/suc-rehearsal"*) cat >"$T/staged.tar"; echo "ssh stage" >>"$EVENTS"; exit 0 ;;
esac
echo "ssh $args" >>"$EVENTS"
echo "step $sub" >>"$EVENTS"
[[ "$sub" == "$FAIL_AT" ]] && exit 1
case "$sub" in
  publish) echo "digest=$DIGEST" ;;
  snapshot) cat "$SNAPSHOT" ;;
  state) echo "the guest's state" ;;
esac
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
SUC_HELPER="$HELPER" SUC_GUEST_SCRIPT="$GUEST_SCRIPT" RH_DEADLINE="$TEST_DEADLINE" RH_POLL=0.1
for f in "$XML" "$BASE_IMAGE" "$SEED" "$GUEST_HOSTKEY_PUB" "$IDENTITY"; do echo x >"$f"; done
echo "ssh-ed25519 AAAA key" >"$GUEST_HOSTKEY_PUB"
ssh_argv() { printf '%s\\n' "$STUBS/guest-ssh"; }
fence_check() { echo fence >>"$EVENTS"; }
if [[ -n "$PROBE_ONLY" ]]; then
  echo "REHEARSE=$REHEARSE TAG=$TAG"
  exit 0
fi
rehearse_suc
"""


def run(
    tmp_path,
    *,
    expect="upgrade",
    guest_version="v1.0.0+k3s1",
    fail_at="",
    snap=None,
    tree=None,
    deadline=1,
    probe_only="",
):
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
    (tmp_path / "snapshot.json").write_text(json.dumps(snap or snapshot()))
    stubs = fake_bin(
        tmp_path / "bin",
        virsh=VIRSH,
        **{"qemu-img": QEMU_IMG, "guest-ssh": SSH},
        logger=LOGGER,
    )
    rendered = write_rendered(tmp_path / "rendered", **(tree or {}))
    args = [
        "--rehearse-suc",
        "--repo",
        str(REPO),
        "--rendered",
        str(rendered),
        "--expect",
        expect,
        "--guest-version",
        guest_version,
    ]
    done = subprocess.run(
        ["bash", str(tmp_path / "driver.sh"), *args],
        env={
            **os.environ,
            "ORCH": str(tmp_path / "orch.sh"),
            "STUBS": str(stubs),
            "T": str(tmp_path),
            "EVENTS": str(tmp_path / "events"),
            "HELPER": str(FILES / "suc_rehearsal.py"),
            "GUEST_SCRIPT": str(FILES / "suc-rehearsal-guest-run.sh"),
            "TEST_DEADLINE": str(deadline),
            "FAIL_AT": fail_at,
            "SNAPSHOT": str(tmp_path / "snapshot.json"),
            "DIGEST": DIGEST,
            "PROBE_ONLY": probe_only,
        },
        capture_output=True,
        text=True,
        timeout=120,
    )
    return Run(tmp_path, done)


@pytest.mark.parametrize(
    ("expect", "snap"),
    [("upgrade", snapshot()), ("red", red_snapshot())],
)
def test_a_passing_rehearsal_runs_every_step_after_the_fence_and_touches_no_drill_evidence(
    tmp_path, expect, snap
):
    r = run(tmp_path, expect=expect, snap=snap)
    assert r.done.returncode == 0, r.done.stdout + r.done.stderr
    assert r.steps[:4] == STEPS
    events = r.events
    assert (
        events.index("fence")
        < events.index("ssh ship")
        < events.index("ssh stage")
        < events.index("step k3s")
    )
    assert "PASS" in r.evidence("rehearsal-verdict.txt")
    assert_cleaned_up(r)
    assert_drill_evidence_untouched(r)
    with tarfile.open(r.t / "staged.tar") as staged:
        names = staged.getnames()
    assert all(n.startswith(("./bundle", "./hand")) or n == "." for n in names), names
    assert not [n for n in names if "token" in n or "s3" in n], names


@pytest.mark.parametrize("fail_at", STEPS)
def test_a_failing_step_tears_the_guest_down_and_leaves_the_drill_evidence_alone(
    tmp_path, fail_at
):
    r = run(tmp_path, fail_at=fail_at)
    assert r.done.returncode == 1
    assert r.steps[: STEPS.index(fail_at) + 1] == STEPS[: STEPS.index(fail_at) + 1]
    assert "snapshot" not in r.steps
    assert r.evidence("rehearsal-state.txt").strip() == "the guest's state"
    assert_cleaned_up(r)
    assert_drill_evidence_untouched(r)


def test_a_verdict_that_never_arrives_fails_after_the_deadline_and_tears_down(tmp_path):
    r = run(tmp_path, snap=snapshot(label="old"), deadline=2)
    assert r.done.returncode == 1
    assert r.steps.count("snapshot") >= 2
    assert "WAIT" in r.evidence("rehearsal-verdict.txt")
    assert_cleaned_up(r)
    assert_drill_evidence_untouched(r)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {"tree": {"plan": plan_without("nodeSelector")}},
            "preparing the bundle failed",
        ),
        ({"guest_version": TARGET}, "no upgrade could happen"),
        ({"expect": "sideways"}, "--expect must be upgrade or red"),
    ],
    ids=["unusable-bundle", "guest-already-at-the-target", "unknown-expectation"],
)
def test_a_rehearsal_that_could_prove_nothing_is_refused_before_a_guest_exists(
    tmp_path, kwargs, message
):
    r = run(tmp_path, **kwargs)
    assert r.done.returncode == 1 and message in r.done.stdout
    assert not any("create" in e for e in r.events)
    assert_cleaned_up(r)
    assert_drill_evidence_untouched(r)


def sourced(r, *args):
    """What the orchestrator's top level leaves set after `source orch.sh ARGS`."""
    return subprocess.run(
        [
            "bash",
            "-c",
            'f=$1; shift; source "$f" "$@"; echo "$REHEARSE $TAG"',
            "_",
            str(r.t / "orch.sh"),
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_without_the_flag_the_orchestrator_is_the_drill_and_with_it_the_tag_is_its_own(
    tmp_path,
):
    r = run(tmp_path, probe_only="1")
    drill = sourced(r)
    assert drill.stdout.split() == ["0", "etcd-restore-drill-vm"], drill.stderr
    rehearsal = sourced(r, "--rehearse-suc")
    assert rehearsal.stdout.split() == ["1", "etcd-drill-suc-rehearsal"], (
        rehearsal.stderr
    )
    assert "unknown argument" in sourced(r, "--bogus").stderr
