"""headlamp's verify Job: its script fails on any answer from headlamp.

The script tests run `headlamp_verify.main` against local ports: an HTTP server stands in for a
port that answers, and a port nothing listens on stands in for one the fence refuses. The render
tests render the tree through `render_tag`, so the Job is checked as Flux receives it in
`headlamp-verify`, and render a copy with the policy edited for the rename test.

Run: uv run pytest k8s/roles/headlamp/tests/test_headlamp_verify.py
"""

import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from _netpol_peers import may_admit_on
from _role_copy import env_of, manifest_docs, only_job, render_role, render_role_copy

import flux_job_verify
import headlamp_verify
from renderer.renderer_lib import cluster
from lib.repo_paths import BUILDER_FILE
from lib.tag_kinds import VERIFY

TAG = "headlamp"


def _serve(status=200):
    """A local server that answers every GET with `status`."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    return server


def _url(server) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}/"


@pytest.fixture
def closed_url():
    """A URL on a bound port nothing listens on, held so that no stand-in server gets it."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        yield f"http://127.0.0.1:{sock.getsockname()[1]}/"


@pytest.fixture
def control():
    # traefik answers a request no route matches with 404, which still proves it was reached.
    server = _serve(404)
    yield server
    server.shutdown()
    server.server_close()


def _env(control_url, headlamp) -> dict[str, str]:
    return {
        "CONTROL_URL": control_url,
        "HEADLAMP_URL": headlamp,
        "HEADLAMP_RENDER_DIGEST8": "abcd1234",
    }


def _main(env: dict[str, str]) -> int:
    """Run the Job's entry point as its `__main__` block does."""
    return flux_job_verify.main(
        "headlamp-verify", headlamp_verify.__doc__, headlamp_verify.run, [], env
    )


def test_a_fenced_headlamp_passes(control, closed_url, capsys):
    assert _main(_env(_url(control), closed_url)) == 0
    out = capsys.readouterr().out
    assert f"control ok: {_url(control)} answered" in out
    assert f"isolated: {closed_url} refused, as intended" in out


@pytest.mark.parametrize("status", [200, 401], ids=["ok", "error-status"])
def test_an_answer_from_headlamp_fails_the_job(control, status, capsys):
    """Any answer is a connection headlamp accepted, an HTTP error status included."""
    server = _serve(status)
    try:
        assert _main(_env(_url(control), _url(server))) == 1
    finally:
        server.shutdown()
        server.server_close()
    err = capsys.readouterr().err
    assert _url(server) in err
    assert "a pod that is not traefik" in err


@pytest.fixture(scope="module")
def flipped_tag() -> cluster.RenderedTag:
    return render_role(TAG)


@pytest.fixture(scope="module")
def flipped(flipped_tag) -> dict:
    return only_job(manifest_docs(flipped_tag.kinds[VERIFY]))


@pytest.fixture(scope="module")
def fence(flipped_tag) -> dict:
    (policy,) = [
        doc
        for doc in manifest_docs(flipped_tag.files)
        if doc["kind"] == "NetworkPolicy" and doc["metadata"]["name"] == TAG
    ]
    return policy


def test_the_flipped_job_dials_the_port_headlamps_fence_covers(flipped, fence):
    """The isolation leg dials the port the fence has a rule for, or a refusal proves nothing."""
    fenced = {
        int(port["port"]) for rule in fence["spec"]["ingress"] for port in rule["ports"]
    }
    env = env_of(flipped)
    url = urlsplit(env["HEADLAMP_URL"])
    assert url.hostname == "headlamp.homelab.svc.cluster.local"
    assert {url.port} == fenced == {4466}
    # The control leg passes on a host that does not resolve, so a wrong name disables it.
    assert env["CONTROL_URL"] == "http://traefik.homelab.svc.cluster.local:80/"


def test_headlamps_fence_does_not_admit_the_verify_pod(flipped, fence):
    """The caller census: admitting `headlamp-verify` would open the hole the Job proves closed."""
    label = flipped["spec"]["template"]["metadata"]["labels"]["app"]
    assert label == "headlamp-verify"
    assert may_admit_on(fence, label) == []


def test_a_headlamp_policy_only_change_renames_the_job(flipped, tmp_path):
    """The policy is what the Job tests, so editing it alone makes Flux run the Job again."""

    def edit_policy(role: Path) -> None:
        builder = role / BUILDER_FILE
        text = builder.read_text()
        callee = 'entry["name"], entry["port"]'
        assert callee in text
        builder.write_text(text.replace(callee, f"{callee} + 1"))

    names = [
        only_job(manifest_docs(tag.kinds[VERIFY]))["metadata"]["name"]
        for tag in (
            render_role_copy(tmp_path / "same", TAG),
            render_role_copy(tmp_path / "edited", TAG, edit_policy),
        )
    ]
    assert names[0] == flipped["metadata"]["name"] != names[1]
