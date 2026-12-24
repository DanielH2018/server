"""The access-log-rotate sidecar exits when the kubelet stops the pod, and for no other reason.

The script is its container's PID 1, where an untrapped SIGTERM is ignored and the rollout waits
out the whole grace period with every site down. A test process is not PID 1, so without the trap
the shell here dies of the signal instead: the exit status and the orphaned `tail` are what tell
the two apart.
"""

import os
import signal
from pathlib import Path

from _container_script import running, wait_until
from _k8s_render import pod_spec, rendered_role_docs
from lib.proc_testing import fake_bin, path_with

LOG = "/var/log/traefik/access.log"
# The script drains for one second; the rest is slack for a loaded host.
STOP_DEADLINE = 3


def _script(log: Path) -> str:
    for _role, _tpl, doc in rendered_role_docs("traefik"):
        if doc["kind"] == "Deployment":
            container = next(
                c
                for c in pod_spec(doc)["containers"]
                if c["name"] == "access-log-rotate"
            )
            return _edited(container["command"][-1], LOG, str(log))
    raise AssertionError("the traefik Deployment did not render")


def _edited(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, f"the script no longer holds one {old!r}"
    return text.replace(old, new)


def _fast(log: Path) -> str:
    """The script with a 100-byte threshold and a 1s pass."""
    script = _edited(_script(log), "sleep 60", "sleep 1")
    return _edited(script, "* 1024 * 1024 ))", "* 0 + 100 ))")


def _members(group: int) -> dict[int, str]:
    """The live processes of a process group, as pid -> command name."""
    found = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            head, _, fields = stat.read_text().rpartition(")")
        except FileNotFoundError, ProcessLookupError:
            continue
        state, _ppid, pgrp = fields.split()[:3]
        if int(pgrp) == group and state != "Z":
            pid, _, name = head.partition(" (")
            found[int(pid)] = name
    return found


def test_a_stop_request_during_the_sleep_ends_the_script_and_its_children(tmp_path):
    log, out = tmp_path / "access.log", tmp_path / "out"
    log.write_text("first\n")
    with running(["sh", "-c", _script(log)], out) as proc:
        wait_until(lambda: "first" in out.read_text(), "tail ships the log")
        wait_until(
            lambda: "sleep" in _members(proc.pid).values(), "the script is in its sleep"
        )
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=STOP_DEADLINE) == 0
        wait_until(lambda: not _members(proc.pid), "no tail or sleep is left running")


def test_a_dead_tail_is_restarted(tmp_path):
    log, out = tmp_path / "access.log", tmp_path / "out"
    log.write_text("first\n")
    script = _edited(_script(log), "sleep 60", "sleep 1")
    with running(["sh", "-c", script], out) as proc:
        wait_until(lambda: "first" in out.read_text(), "tail ships the log")
        tail = next(p for p, name in _members(proc.pid).items() if name == "tail")
        os.kill(tail, signal.SIGKILL)
        wait_until(
            lambda: out.read_text().count("first") == 2, "a new tail reads the log"
        )
        assert "tail exited, restarting" in out.read_text()


def test_a_full_log_is_rotated_and_later_lines_still_ship(tmp_path):
    log, out = tmp_path / "access.log", tmp_path / "out"
    log.write_text("first\n" * 20)
    with running(["sh", "-c", _fast(log)], out):
        wait_until(
            lambda: (tmp_path / "access.log.1").exists() and not log.stat().st_size,
            "the log is rotated",
        )
        with log.open("a") as stream:
            stream.write("second\n")
        wait_until(
            lambda: "second" in out.read_text(), "the new tail ships the next line"
        )
    assert (tmp_path / "access.log.1").read_text() == "first\n" * 20


def test_a_log_that_cannot_be_copied_is_still_truncated_and_shipped(tmp_path):
    log, out = tmp_path / "access.log", tmp_path / "out"
    log.write_text("first\n" * 20)
    path = path_with(fake_bin(tmp_path / "bin", cp="exit 1\n"))
    with running(["env", f"PATH={path}", "sh", "-c", _fast(log)], out) as proc:
        wait_until(lambda: not log.stat().st_size, "the log is truncated")
        with log.open("a") as stream:
            stream.write("second\n")
        wait_until(
            lambda: "second" in out.read_text(), "the new tail ships the next line"
        )
        assert proc.poll() is None
    assert "could not copy" in out.read_text()


def test_a_log_that_cannot_be_truncated_is_tried_again(tmp_path):
    log, out = tmp_path / "access.log", tmp_path / "out"
    log.write_text("first\n" * 20)
    log.chmod(0o444)
    with running(["sh", "-c", _fast(log)], out):
        wait_until(lambda: "could not truncate" in out.read_text(), "the failure logs")
        log.chmod(0o644)
        wait_until(lambda: not log.stat().st_size, "a later pass truncates the log")
