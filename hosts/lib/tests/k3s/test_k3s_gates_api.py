"""The transport, the poll loop and the command line of `k3s_gates`.

The transport tests run `Api` against a real local HTTP server, so the timeout, the bearer
header and every error path are measured on a socket, not on a stub that returns what the
test wants.
"""

import http.server
import io
import threading
import time
from typing import ClassVar

import pytest

import k3s_gates
from k3s_gates import Api, ReadError


# How long `/slow` holds a request, and the bound a read cut off at a 0.2 s timeout must meet.
STALLED = 30.0
CUT_OFF_BY = 5.0


class _Handler(http.server.BaseHTTPRequestHandler):
    seen_auth: ClassVar[list[str]] = []
    # Set when the fixture ends, so a `/slow` thread does not outlive its test.
    release: ClassVar[threading.Event] = threading.Event()

    def do_GET(self):
        type(self).seen_auth.append(self.headers.get("Authorization", ""))
        if self.path == "/ok":
            body, code = b'{"items": [1]}', 200
        elif self.path == "/forbidden":
            body, code = b'{"kind": "Status"}', 403
        elif self.path == "/text":
            body, code = b"not json", 200
        elif self.path == "/array":
            body, code = b"[1]", 200
        elif self.path == "/slow":
            type(self).release.wait(STALLED)
            body, code = b"{}", 200
        else:
            body, code = b"{}", 404
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


@pytest.fixture
def server():
    _Handler.seen_auth = []
    _Handler.release = threading.Event()
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    _Handler.release.set()
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def token(tmp_path) -> str:
    path = tmp_path / "token"
    path.write_text("s3cret\n")
    return str(path)


def test_a_read_is_a_json_object_and_sends_the_bearer_token(server, token):
    assert Api(server, token, "/nope")("/ok") == {"items": [1]}
    assert _Handler.seen_auth == ["Bearer s3cret"]


@pytest.mark.parametrize("path", ["/forbidden", "/missing", "/text", "/array"])
def test_an_error_status_or_an_unusable_body_is_refused(path, server, token):
    with pytest.raises(ReadError):
        Api(server, token, "/nope")(path)


def test_a_slow_server_is_cut_off_at_the_read_timeout(server, token):
    started = time.monotonic()
    with pytest.raises(ReadError):
        Api(server, token, "/nope", timeout=0.2)("/slow")
    assert time.monotonic() - started < CUT_OFF_BY


def test_a_passed_deadline_refuses_every_read(server, token):
    api = Api(server, token, "/nope", deadline=time.monotonic() - 1)
    with pytest.raises(ReadError, match="deadline"):
        api("/ok")


def test_a_near_deadline_shortens_the_read_timeout(server, token):
    api = Api(server, token, "/nope", timeout=10, deadline=time.monotonic() + 0.2)
    started = time.monotonic()
    with pytest.raises(ReadError):
        api("/slow")
    assert time.monotonic() - started < CUT_OFF_BY


def _loop(rounds, **kwargs):
    """Run `wait_for_pass` over checks that refuse for the first `rounds` rounds."""
    calls = {"n": 0}

    def check():
        calls["n"] += 1
        return ["still down"] if calls["n"] <= rounds else []

    slept, out = [], io.StringIO()
    clock = iter(range(0, 10_000, 30))
    code = k3s_gates.wait_for_pass(
        [("thing", check)],
        [],
        poll=30,
        sleep=slept.append,
        clock=lambda: next(clock),
        out=out,
        **kwargs,
    )
    return code, slept, out.getvalue()


def test_the_loop_passes_once_the_refusal_clears():
    code, slept, out = _loop(2, once=False, max_wait=None)
    assert (code, slept) == (0, [30, 30])
    assert out.count("REFUSE thing: still down") == 2
    assert "PASS" in out


def test_the_loop_gives_up_at_max_wait_instead_of_polling_forever():
    code, slept, out = _loop(10**6, once=False, max_wait=100)
    assert code == 1
    assert 0 < len(slept) <= 4
    assert "REFUSED: 1 check(s) refused" in out


def test_a_single_pass_refuses_without_sleeping():
    code, slept, _ = _loop(1, once=True, max_wait=None)
    assert (code, slept) == (1, [])


def test_main_runs_host_mode_against_a_server_and_refuses_when_a_path_is_missing(
    server, token, capsys
):
    """Every path the server lacks is a 404, so the fake cluster refuses, and the exit is 1."""
    code = k3s_gates.main(
        ["host", "--server", server, "--token-file", token, "--ca-file", "/nope"]
    )
    assert code == 1
    assert "REFUSE volumes:" in capsys.readouterr().out
