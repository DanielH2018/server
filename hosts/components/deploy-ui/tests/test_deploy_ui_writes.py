"""Every guard has an accept case and a reject case."""

import os
import signal
import subprocess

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


@pytest.mark.parametrize(
    ("header", "sent", "word"),
    [
        pytest.param("X-Deploy-UI", None, "X-Deploy-UI", id="no custom header"),
        pytest.param(
            "Content-Type", "application/x-www-form-urlencoded", "json", id="a form"
        ),
    ],
)
def test_a_write_a_cross_site_form_could_send_is_flagged(creds, header, sent, word):
    headers = {k: v for k, v in WRITE.items() if k != header}
    if sent is not None:
        headers[header] = sent
    assert word in refused(w.write_allowed(headers, creds))


@pytest.mark.parametrize("sent", [None, "another-key", "cl\u00e9"])
def test_a_write_without_the_routes_key_is_flagged(creds, sent):
    headers = {k: v for k, v in WRITE.items() if k != w.KEY_HEADER}
    if sent is not None:
        headers[w.KEY_HEADER] = sent
    assert "route" in refused(w.write_allowed(headers, creds))


@pytest.mark.parametrize("stored", [None, "\n"])
def test_a_write_without_a_loaded_key_is_flagged(tmp_path, stored):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Trust
    if stored is not None:
        (tmp_path / w.PROXY_KEY).write_text(stored)
    for sent in (KEY, ""):
        headers = {**WRITE, w.KEY_HEADER: sent}
        assert "not loaded" in refused(w.write_allowed(headers, tmp_path))
    assert "not loaded" in refused(w.write_allowed(WRITE, None))


def test_terminate_stops_the_pid_and_its_child_and_spares_its_group():
    with subprocess.Popen(
        ["sh", "-c", "sleep 30 & echo $!; wait"],
        stdout=subprocess.PIPE,
        text=True,
        process_group=0,
    ) as proc:
        assert proc.stdout is not None
        with subprocess.Popen(["sleep", "30"], process_group=proc.pid) as sibling:
            try:
                child = int(proc.stdout.readline())
                w.terminate(proc.pid)
                assert wait_for_exit(proc.pid, 5), "the pid is still alive"
                assert wait_for_exit(child, 5), "its child is still alive"
                assert not wait_for_exit(sibling.pid, 0.2), "the group was signalled"
            finally:
                os.killpg(proc.pid, signal.SIGKILL)
