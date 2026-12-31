"""prowlarr's verify Job: its script fails on any answer from flaresolverr.

The script tests run the Job's entry point against local ports: an HTTP server stands in for a
port that answers, and a port nothing listens on stands in for one the fence refuses. The render
tests render the builder's `verify(ctx)` through `render_tag`, so the Job is checked as Flux
receives it in `prowlarr-verify`. ADR-0020 records the decision.

Run: uv run pytest k8s/roles/prowlarr/tests/test_prowlarr_verify.py
"""

import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest
from _netpol_peers import may_admit_on

import flux_job_verify
import prowlarr_verify
from _role_copy import env_of, manifest_docs, only_job, render_role, render_role_copy
from lib.repo_paths import BUILDER_FILE
from renderer.renderer_lib import cluster
from lib.tag_kinds import VERIFY

TAG = "prowlarr"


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
    """A URL on a local port nothing listens on, so a connect to it is refused.

    The socket stays bound, without listening, until the test ends. Linux refuses a connect to
    a bound port that is not listening, and no other socket can bind it meanwhile. A released
    port can be handed to a stand-in server, in this test or in another xdist worker, and the
    leg then reads an answer instead of a refusal (#6480).
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        yield f"http://127.0.0.1:{sock.getsockname()[1]}/"


@pytest.fixture
def control():
    # prowlarr answers an unauthenticated request with 401, which still proves it was reached.
    server = _serve(401)
    yield server
    server.shutdown()
    server.server_close()


def _env(control_url, flaresolverr) -> dict[str, str]:
    return {
        "CONTROL_URL": control_url,
        "FLARESOLVERR_URL": flaresolverr,
        "PROWLARR_RENDER_DIGEST8": "abcd1234",
    }


def _main(env: dict[str, str]) -> int:
    """Run the Job's entry point as its `__main__` block does."""
    return flux_job_verify.main(
        "prowlarr-verify", prowlarr_verify.__doc__, prowlarr_verify.run, [], env
    )


def test_a_fenced_flaresolverr_passes(control, closed_url, capsys):
    assert _main(_env(_url(control), closed_url)) == 0
    out = capsys.readouterr().out
    assert "verifying prowlarr's render abcd1234" in out
    assert f"control ok: {_url(control)} answered" in out
    assert f"isolated: {closed_url} refused, as intended" in out


@pytest.mark.parametrize("status", [200, 405], ids=["ok", "error-status"])
def test_an_answer_from_flaresolverr_fails_the_job(control, status, capsys):
    """Any answer is a connection flaresolverr accepted, an HTTP error status included."""
    server = _serve(status)
    try:
        assert _main(_env(_url(control), _url(server))) == 1
    finally:
        server.shutdown()
        server.server_close()
    err = capsys.readouterr().err
    assert _url(server) in err
    assert "a pod that is not prowlarr" in err


@pytest.fixture(scope="module")
def flipped_tag() -> cluster.RenderedTag:
    return render_role(TAG)


@pytest.fixture(scope="module")
def flipped(flipped_tag) -> list[dict]:
    return manifest_docs(flipped_tag.kinds[VERIFY])


def _policy(rendered: cluster.RenderedTag, name: str) -> dict:
    (policy,) = [
        doc
        for doc in manifest_docs(rendered.files)
        if doc["kind"] == "NetworkPolicy" and doc["metadata"]["name"] == name
    ]
    return policy


def test_the_flipped_job_dials_the_port_flaresolverrs_fence_covers(
    flipped, flipped_tag
):
    """The isolation leg dials the port the fence has a rule for, or a refusal proves nothing."""
    policy = _policy(flipped_tag, "flaresolverr")
    fenced = {
        int(port["port"])
        for rule in policy["spec"]["ingress"]
        for port in rule["ports"]
    }
    url = urlsplit(env_of(only_job(flipped))["FLARESOLVERR_URL"])
    assert url.hostname == "flaresolverr.homelab.svc.cluster.local"
    assert {url.port} == fenced == {8191}


def test_flaresolverrs_fence_does_not_admit_the_verify_pod(flipped, flipped_tag):
    """The caller census: admitting `prowlarr-verify` would open the hole the Job proves closed."""
    label = only_job(flipped)["spec"]["template"]["metadata"]["labels"]["app"]
    assert label == "prowlarr-verify"
    assert may_admit_on(_policy(flipped_tag, "flaresolverr"), label) == []


def _admit_sonarr(role) -> None:
    builder = role / BUILDER_FILE
    text = builder.read_text()
    assert '["prowlarr"]\n' in text
    builder.write_text(text.replace('["prowlarr"]\n', '["prowlarr", "sonarr"]\n'))


def test_a_flaresolverr_policy_only_change_renames_the_job(tmp_path):
    """The policy is what the Job tests, so editing it alone makes Flux run the Job again."""
    names = [
        only_job(
            manifest_docs(render_role_copy(tmp_path / name, TAG, edit).kinds[VERIFY])
        )["metadata"]["name"]
        for name, edit in (("before", None), ("after", _admit_sonarr))
    ]
    assert names[0] != names[1]
