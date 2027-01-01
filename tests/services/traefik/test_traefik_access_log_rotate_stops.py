"""The access-log-rotate sidecar ships the access log until the kubelet stops the pod.

It replaces credentials on the way, and it exits for no other reason than the stop.

The script is its container's PID 1, where an untrapped SIGTERM is ignored and the rollout waits
out the whole grace period with every site down. A test process is not PID 1, so without the trap
the shell here dies of the signal instead: the exit status and the orphaned `tail` are what tell
the two apart.

Every tool the script runs is busybox's, as in the container's alpine image: its `sed` cannot
flush each line, and its `tail` outlives the filter until the next line.
"""

import itertools
import json
import os
import shutil
import signal
from pathlib import Path

import pytest
from _container_script import running, wait_until
from _k8s_render import pod_spec, rendered_role_docs

from lib.proc_testing import run

LOG = "/var/log/traefik/access.log"
# The script drains for one second; the rest is slack for a loaded host.
STOP_DEADLINE = 3
# A stand-in for each value, with no entropy for gitleaks to read as a credential.
VALUE = "f" * 64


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


def _command(script: str, tmp_path: Path) -> list[str]:
    """`script` under busybox's shell, with busybox's tools alone on PATH."""
    busybox = shutil.which("busybox")
    assert busybox is not None, "these tests need busybox, for its shell and tools"
    tools = tmp_path / "tools"
    tools.mkdir()
    run([busybox, "--install", "-s", str(tools)], check=True)
    return ["/usr/bin/env", f"PATH={tools}", busybox, "sh", "-c", script]


def _access_line(path: str, count: int = 0) -> str:
    """An access line, its fields in Traefik's order and its `&` as Go's JSON encoder writes it."""
    fields = {
        "ClientHost": "10.0.0.5",
        "DownstreamStatus": 200,
        "Duration": 1200,
        "RequestCount": count,
        "RequestPath": path,
        "RouterName": "homelab-app@kubernetescrd",
    }
    return json.dumps(fields, separators=(",", ":")).replace("&", "\\u0026")


def _member(group: int, name: str) -> int:
    return next(pid for pid, found in _members(group).items() if found == name)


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
    with running(_command(_script(log), tmp_path), out) as proc:
        wait_until(lambda: "first" in out.read_text(), "tail ships the log")
        wait_until(
            lambda: "sleep" in _members(proc.pid).values(), "the script is in its sleep"
        )
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=STOP_DEADLINE) == 0
        wait_until(lambda: not _members(proc.pid), "no child is left running")


@pytest.mark.parametrize("name", ["tail", "awk"])
def test_a_dead_tail_or_filter_is_restarted(tmp_path, name):
    log, out = tmp_path / "access.log", tmp_path / "out"
    log.write_text("first\n")
    script = _edited(_script(log), "sleep 60", "sleep 1")
    with running(_command(script, tmp_path), out) as proc:
        wait_until(lambda: "first" in out.read_text(), "tail ships the log")
        os.kill(_member(proc.pid, name), signal.SIGKILL)
        wait_until(
            lambda: out.read_text().count("first") == 2, "a new tail reads the log"
        )
        assert "restarting" in out.read_text()
        with log.open("a") as stream:
            stream.write("second\n")
        wait_until(lambda: "second" in out.read_text(), "the next line ships")
        assert sorted(_members(proc.pid).values()).count(name) == 1


def test_a_full_log_is_rotated_and_later_lines_still_ship(tmp_path):
    log, out = tmp_path / "access.log", tmp_path / "out"
    log.write_text("first\n" * 20)
    with running(_command(_fast(log), tmp_path), out):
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


def test_lines_that_arrive_during_a_rotation_ship_whole_and_in_order(tmp_path):
    log, out = tmp_path / "access.log", tmp_path / "out"
    lines = (
        _access_line(f"/api/webhook/{VALUE}", number) + "\n"
        for number in itertools.count()
    )
    log.write_text("".join(itertools.islice(lines, 200)))
    # Far above what the lines below add while the script rotates, or it stops rotating.
    script = _edited(_fast(log), "* 0 + 100 ))", "* 0 + 30000 ))")
    with running(_command(script, tmp_path), out) as proc, log.open("a") as stream:

        def shipped_since_the_rotation() -> bool:
            stream.write(next(lines))
            stream.flush()
            rotated = tmp_path / "access.log.1"
            if not rotated.exists():
                return False
            # `cp` creates the file before it has written whole lines to it.
            copied = rotated.read_text()
            if not copied.endswith("\n"):
                return False
            last = json.loads(copied.splitlines()[-1])["RequestCount"]
            return f'"RequestCount":{last + 60},' in out.read_text()

        wait_until(shipped_since_the_rotation, "lines ship after the rotation")
        members = list(_members(proc.pid).values())
        assert members.count("tail") == members.count("awk") == 1
    whole = out.read_text().rpartition("\n")[0].splitlines()
    shipped = [json.loads(line) for line in whole]
    counts = [line["RequestCount"] for line in shipped]
    assert counts == sorted(set(counts))
    assert {line["RequestPath"] for line in shipped} == {"/api/webhook/<redacted>"}


@pytest.mark.parametrize(
    ("path", "shipped"),
    [
        (f"/api/webhook/{VALUE}?a=1", "/api/webhook/<redacted>?a=1"),
        ("/api/webhook/short", "/api/webhook/<redacted>"),
        (
            f"/x?a=1&access_token={VALUE}&b=2&access_token={VALUE}",
            "/x?a=1&access_token=<redacted>&b=2&access_token=<redacted>",
        ),
        ("/api/webhooks?page=2&token_hint=1", "/api/webhooks?page=2&token_hint=1"),
    ],
)
def test_a_line_ships_at_once_with_only_its_credentials_replaced(
    tmp_path, path, shipped
):
    log, out = tmp_path / "access.log", tmp_path / "out"
    log.write_text(_access_line(path) + "\n")
    with running(_command(_script(log), tmp_path), out):
        wait_until(lambda: out.read_text().endswith("\n"), "the line ships")
    assert out.read_text() == _access_line(shipped) + "\n"


def test_a_pipe_that_cannot_be_made_is_tried_again(tmp_path):
    log, out = tmp_path / "access.log", tmp_path / "out"
    log.write_text("first\n")
    pipe = tmp_path / "access.log.pipe"
    pipe.touch()
    script = _edited(_script(log), "sleep 60", "sleep 1")
    with running(_command(script, tmp_path), out):
        wait_until(lambda: "could not make" in out.read_text(), "the failure logs")
        assert not pipe.stat().st_size
        pipe.unlink()
        wait_until(lambda: "first" in out.read_text(), "a later pass ships the log")


def test_a_log_that_cannot_be_copied_is_still_truncated_and_shipped(tmp_path):
    log, out = tmp_path / "logs" / "access.log", tmp_path / "out"
    log.parent.mkdir()
    # The pipe a stopped container leaves in the volume, which the next one uses again.
    os.mkfifo(f"{log}.pipe")
    log.write_text("first\n" * 20)
    log.parent.chmod(0o555)
    with running(_command(_fast(log), tmp_path), out) as proc:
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
    with running(_command(_fast(log), tmp_path), out):
        wait_until(lambda: "could not truncate" in out.read_text(), "the failure logs")
        log.chmod(0o644)
        wait_until(lambda: not log.stat().st_size, "a later pass truncates the log")
