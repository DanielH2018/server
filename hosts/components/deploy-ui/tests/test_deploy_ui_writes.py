"""Every guard has an accept case and a reject case."""

import subprocess
import threading

import pytest

from deploy_ui_lib import deploy_ui_writes as w
from _process_waits import wait_for_exit


KEY = "route-key-value"
WRITE = {
    "X-Deploy-UI": "1",
    "Content-Type": "application/json",
    w.KEY_HEADER: KEY,
}


@pytest.fixture
def creds(tmp_path):
    (tmp_path / w.PROXY_KEY).write_text(KEY + "\n")
    return tmp_path


def refused(reason: str | None) -> str:
    """A guard's refusal text; fails the test when the guard let the request through."""
    assert reason is not None, "the guard accepted a request it should refuse"
    return reason


def test_write_allowed_headers_key_and_json_is_clean(creds):
    assert w.write_allowed(WRITE, creds) is None


def test_write_allowed_missing_header_is_flagged(creds):
    headers = {k: v for k, v in WRITE.items() if k != "X-Deploy-UI"}
    assert "X-Deploy-UI" in refused(w.write_allowed(headers, creds))


def test_write_allowed_form_body_is_flagged(creds):
    headers = {**WRITE, "Content-Type": "application/x-www-form-urlencoded"}
    assert "json" in refused(w.write_allowed(headers, creds))


@pytest.mark.parametrize("sent", [None, "", "another-key", "cl\u00e9"])
def test_a_write_without_the_routes_key_is_flagged(creds, sent):
    headers = {k: v for k, v in WRITE.items() if k != w.KEY_HEADER}
    if sent is not None:
        headers[w.KEY_HEADER] = sent
    assert "route" in refused(w.write_allowed(headers, creds))


@pytest.mark.parametrize("stored", [None, "", "\n"])
def test_a_write_without_a_loaded_key_is_flagged(tmp_path, stored):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Trust
    if stored is not None:
        (tmp_path / w.PROXY_KEY).write_text(stored)
    for sent in (KEY, ""):
        headers = {**WRITE, w.KEY_HEADER: sent}
        assert "not loaded" in refused(w.write_allowed(headers, tmp_path))
    assert "not loaded" in refused(w.write_allowed(WRITE, None))


def test_guard_cancel_listed_pid_is_clean():
    assert w.guard_cancel(4321, {4321}) is None


def test_guard_cancel_unlisted_pid_is_flagged():
    assert "4321" in refused(w.guard_cancel(4321, {9}))


def test_terminate_kills_the_pid():
    proc = subprocess.Popen(["sh", "-c", "sleep 30"], start_new_session=True)
    threading.Thread(target=proc.wait, daemon=True).start()
    w.terminate(proc.pid)
    assert wait_for_exit(proc.pid), "still alive"


def test_audit_writes_its_line_to_the_units_stderr(capsys):
    w.audit("action=cancel pid=4321")
    assert capsys.readouterr().err == "action=cancel pid=4321\n"
