#!/usr/bin/env python3
"""The restore drill keeps its state in a ConfigMap (H2.3c), and survives a signal and BusyBox.

These tests RUN the rendered script through the shared harness in `_restore_drill.py`, whose fake
API keeps the ConfigMap across runs. They cover the NotFound arm, the stamp-before-restore
ordering, the TERM and INT traps, the sweep of a killed run's leftovers, and a `mktemp` template
that BusyBox accepts. The image leg in `test_longhorn_restore_drill_image.py` runs the last of
those under the pinned runner image.

Run: uv run pytest tests/longhorn/test_longhorn_restore_drill_state.py
"""

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from _helpers import load_yaml
from _restore_drill import DRILL_DEFAULTS, add_drill_volume, harness
from lib import yaml_fast
from lib.json_types import as_object

A = "a-config"
B = "b-config"

_OLD = 1_700_000_000


@pytest.mark.parametrize(
    ("cm", "env", "message"),
    [
        (False, {}, "stamp ConfigMap absent"),
        (True, {"K3S_STUB_GET_CM": "fail"}, "cannot read the stamp ConfigMap"),
    ],
    ids=["not-found", "unreadable"],
)
def test_a_run_that_cannot_read_the_stamps_fails_with_its_own_message_and_restores_nothing(
    tmp_path: Path, cm: bool, env: dict, message: str
) -> None:
    run = harness(tmp_path, [A], cm=cm)
    proc = run(restore="pass", env=env)
    assert proc.returncode == 1
    assert message in proc.stderr, proc.stderr
    assert not [c for c in run.calls if "apply -f" in c or "patch" in c]


def test_a_failed_attempt_stamp_restores_nothing(tmp_path: Path) -> None:
    """The attempt is stamped before the restore, and a stamp that fails stops the run."""
    run = harness(tmp_path, [A])
    proc = run(restore="pass", env={"K3S_STUB_PATCH_FAILS": '"attempts.'})
    assert proc.returncode == 1
    assert "cannot stamp the attempt" in proc.stderr, proc.stderr
    assert not [c for c in run.calls if "apply -f" in c]


def test_the_seen_key_is_written_once_and_never_refreshed(tmp_path: Path) -> None:
    """Only a write-once join marker answers "has this volume had a fair chance"."""
    run = harness(tmp_path, [A, B])
    run.seed({f"seen.{A}": _OLD})
    run()
    assert run.cm[f"seen.{A}"] == str(_OLD)
    assert int(run.cm[f"seen.{B}"]) > _OLD


@pytest.mark.parametrize(
    ("sig", "status"), [(signal.SIGTERM, 143), (signal.SIGINT, 130)]
)
def test_a_signal_during_the_restore_wait_runs_cleanup_through_the_exit(
    tmp_path: Path, sig: signal.Signals, status: int
) -> None:
    """In a pod bash is PID 1 and ignores a signal it has no handler for, so the traps matter.

    The group is signalled, so the script's `sleep 10` poll ends and bash reaches its trap at
    once. Signalling the script alone would also pass, ten seconds later.

    Under load, about 1 run in 1000 takes the signal at a moment where TERM waits out one
    `sleep 10` and bash loses INT and keeps polling, so the test sends the signal once more. The
    wait before that resend outlasts one poll, because a resend inside `cleanup` cuts it short.
    """
    run = harness(tmp_path, [A])
    proc = subprocess.Popen(
        ["bash", str(run.script)],
        env=run.child_env("pass", {"K3S_STUB_VOLSTATE": "creating"}),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    )
    try:
        deadline = time.monotonic() + 20
        while not any("get volume restore-drill-" in c for c in run.calls):
            assert time.monotonic() < deadline, "the drill never reached its wait loop"
            time.sleep(0.05)
        os.killpg(proc.pid, sig)
        try:
            returncode = proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, sig)
            returncode = proc.wait(timeout=20)
        assert returncode == status
    finally:
        # An unreaped Popen warns from its deallocator, which fails whichever test runs then.
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
    assert any(f"delete volume restore-drill-{A}" in c for c in run.calls), run.calls


# The drill's `date +%s`, fixed so a Volume's age is exact.
_FROZEN_CLOCK = {"BASH_FUNC_date%%": f"() {{ printf '%s' {_OLD}; }}"}


def _deadline_and_grace() -> int:
    defaults: dict = as_object(load_yaml(DRILL_DEFAULTS), "defaults/main.yml")
    return (
        defaults["longhorn_restore_drill_deadline_seconds"]
        + defaults["longhorn_restore_drill_grace_seconds"]
    )


def test_the_next_run_sweeps_a_leftover_past_the_deadline_and_grace(
    tmp_path: Path,
) -> None:
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#A SIGKILL leaves leftovers; a stuck one blocks every nightly drill
    run = harness(tmp_path, [A])
    add_drill_volume(run, f"restore-drill-{B}", _OLD - _deadline_and_grace() - 1)

    proc = run(env=_FROZEN_CLOCK)

    assert f"SWEPT: restore-drill-{B}" in proc.stdout
    deletes = [c for c in run.calls if f"restore-drill-{B}" in c]
    assert [c.split("delete ")[1].split()[0] for c in deletes] == [
        "pod",
        "pvc",
        "pv",
        "volume",
    ]
    assert run.calls.index(deletes[-1]) < next(
        i for i, c in enumerate(run.calls) if "apply -f" in c
    )


def test_the_drill_volume_is_created_out_of_the_default_backup_group(
    tmp_path: Path,
) -> None:
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#A SIGKILL leaves leftovers; a stuck one blocks every nightly drill
    run = harness(tmp_path, [A])

    run(env=_FROZEN_CLOCK)

    docs: list[dict] = [
        as_object(d, "applied.yaml")
        for d in yaml_fast.safe_load_all((run.fixtures / "applied.yaml").read_text())
    ]
    drill_volume = next(d for d in docs if d["kind"] == "Volume")
    assert drill_volume["metadata"]["labels"] == {
        "recurring-job-group.longhorn.io/no-backup": "enabled"
    }


def test_a_volume_a_live_run_can_hold_is_not_swept(tmp_path: Path) -> None:
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#A SIGKILL leaves leftovers; a stuck one blocks every nightly drill
    run = harness(tmp_path, [A])
    add_drill_volume(run, f"restore-drill-{B}", _OLD - _deadline_and_grace())

    proc = run(env=_FROZEN_CLOCK)

    assert "SWEPT" not in proc.stdout
    assert not any(f"restore-drill-{B}" in c for c in run.calls), run.calls


@pytest.mark.parametrize("kind", ["pod", "pvc", "pv", "volume"])
def test_a_leftover_that_cannot_be_removed_fails_the_run_before_any_restore(
    tmp_path: Path, kind: str
) -> None:
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#A SIGKILL leaves leftovers; a stuck one blocks every nightly drill
    run = harness(tmp_path, [A])
    add_drill_volume(run, f"restore-drill-{B}", _OLD - _deadline_and_grace() - 1)

    proc = run(
        env={
            **_FROZEN_CLOCK,
            "K3S_STUB_DELETE_FAILS": f"delete {kind} restore-drill-{B}",
        }
    )

    assert proc.returncode == 1
    assert f"cannot remove the leftover restore-drill-{B}" in proc.stderr
    assert "SWEPT" not in proc.stdout
    assert not any("apply -f" in c for c in run.calls), run.calls
    if kind != "volume":
        assert not any(f"delete volume restore-drill-{B}" in c for c in run.calls)


def test_every_teardown_delete_is_bounded(tmp_path: Path) -> None:
    run = harness(tmp_path, [A])
    add_drill_volume(run, f"restore-drill-{B}", _OLD - _deadline_and_grace() - 1)

    run(env=_FROZEN_CLOCK)

    defaults: dict = as_object(load_yaml(DRILL_DEFAULTS), "defaults/main.yml")
    timeout = defaults["longhorn_restore_drill_delete_timeout_seconds"]
    deletes = [c for c in run.calls if " delete " in f" {c}"]
    assert len(deletes) == 8, "the sweep's four deletes and `cleanup`'s four"
    assert all(f"--timeout={timeout}s" in c for c in deletes), deletes


# BusyBox hands the template to mkstemp, which requires it to end in XXXXXX; GNU mktemp does not.
_BUSYBOX_MKTEMP = (
    '() { case "$1" in *XXXXXX) command mktemp "$@" ;; '
    '*) echo "mktemp: Invalid argument" >&2; return 1 ;; esac; }'
)


def test_the_manifest_template_ends_in_xxxxxx_for_busybox_mktemp(
    tmp_path: Path,
) -> None:
    """With a suffix, MANIFEST is empty and every run ends in `could not create the drill volume`."""
    run = harness(tmp_path, [A])
    proc = run(restore="pass", env={"BASH_FUNC_mktemp%%": _BUSYBOX_MKTEMP})
    assert "Invalid argument" not in proc.stderr, proc.stderr
    assert proc.returncode == 0, proc.stderr
