"""Every guard has an accept case and a reject case."""

import subprocess
import threading

from deploy_ui_lib import deploy_ui_writes as w
from _process_waits import wait_for_exit


def refused(reason: str | None) -> str:
    """A guard's refusal text; fails the test when the guard let the request through."""
    assert reason is not None, "the guard accepted a request it should refuse"
    return reason


def test_write_allowed_header_and_json_is_clean():
    assert (
        w.write_allowed({"X-Deploy-UI": "1", "Content-Type": "application/json"})
        is None
    )


def test_write_allowed_missing_header_is_flagged():
    assert "X-Deploy-UI" in refused(
        w.write_allowed({"Content-Type": "application/json"})
    )


def test_write_allowed_form_body_is_flagged():
    assert "json" in refused(
        w.write_allowed(
            {"X-Deploy-UI": "1", "Content-Type": "application/x-www-form-urlencoded"}
        )
    )


def test_guard_cancel_listed_pid_is_clean():
    assert w.guard_cancel(4321, {4321}) is None


def test_guard_cancel_unlisted_pid_is_flagged():
    assert "4321" in refused(w.guard_cancel(4321, {9}))


def test_terminate_kills_the_pid():
    proc = subprocess.Popen(["sh", "-c", "sleep 30"], start_new_session=True)
    threading.Thread(target=proc.wait, daemon=True).start()
    w.terminate(proc.pid)
    assert wait_for_exit(proc.pid), "still alive"


def test_audit_writes_its_line_to_the_units_stderr(capsys, monkeypatch):
    def no_subprocess(*_args, **_kwargs):
        raise AssertionError("audit ran a subprocess")

    monkeypatch.setattr(subprocess, "run", no_subprocess)
    w.audit("action=cancel pid=4321")
    assert capsys.readouterr().err == "action=cancel pid=4321\n"
