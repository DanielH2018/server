"""n8n's verify Job: its script fails on any answer from n8n.

The script tests run the Job's entry point against local ports: an HTTP server stands in for a port
that answers, and a port nothing listens on stands in for one the fence refuses. The render
tests render a copy of the n8n role, so one test can edit the builder's policy and leave the tree
alone.
ADR-0020 records the decision.

Run: uv run pytest k8s/roles/n8n/tests/test_n8n_verify.py
"""

import shutil
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

import flux_job_verify
import n8n_verify
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES
from lib.repo_paths import BUILDER_FILE
from renderer import shadow_diff
from renderer.renderer_lib import cluster
from renderer.renderer_lib.context import load_stubs
from lib.tag_kinds import VERIFY

TAG = "n8n"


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
    port can be handed to the next stand-in server, in this test or in another xdist worker,
    and the leg then reads an answer instead of a refusal (#6480).
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        yield f"http://127.0.0.1:{sock.getsockname()[1]}/"


@pytest.fixture
def control():
    server = _serve()
    yield server
    server.shutdown()
    server.server_close()


def _env(control_url, web, broker) -> dict[str, str]:
    return {
        "CONTROL_URL": control_url,
        "N8N_WEB_URL": web,
        "N8N_BROKER_URL": broker,
        "N8N_RENDER_DIGEST8": "abcd1234",
    }


def _main(env: dict[str, str]) -> int:
    """Run the Job's entry point as its `__main__` block does."""
    return flux_job_verify.main(
        "n8n-verify", n8n_verify.__doc__, n8n_verify.run, [], env
    )


def test_a_fenced_n8n_passes(control, closed_url, capsys):
    assert _main(_env(_url(control), closed_url, closed_url)) == 0
    out = capsys.readouterr().out
    assert f"control ok: {_url(control)} answered" in out
    assert out.count("refused, as intended") == 2


@pytest.mark.parametrize("status", [200, 404], ids=["ok", "error-status"])
@pytest.mark.parametrize("leg", ["N8N_WEB_URL", "N8N_BROKER_URL"])
def test_an_answer_from_either_n8n_port_fails_the_job(
    control, closed_url, leg, status, capsys
):
    """Any answer is a connection n8n accepted, an HTTP error status included."""
    server = _serve(status)
    try:
        env = {**_env(_url(control), closed_url, closed_url), leg: _url(server)}
        assert _main(env) == 1
    finally:
        server.shutdown()
        server.server_close()
    err = capsys.readouterr().err
    assert _url(server) in err
    assert "n8n-broker is not taking effect" in err


@pytest.fixture(scope="module")
def stubs(tmp_path_factory):
    path = tmp_path_factory.mktemp("stubs") / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(path)]) == 0
    return load_stubs(path)


def _flip(roles, stubs, edit_policy=False) -> cluster.RenderedTag:
    """Render a copy of the role, its policy edited when `edit_policy` is set."""
    shutil.copytree(K8S_ROLES / TAG, roles / TAG)
    if edit_policy:
        builder = roles / TAG / BUILDER_FILE
        source = builder.read_text()
        assert 'peers("n8n-runners")' in source
        builder.write_text(
            source.replace('peers("n8n-runners")', 'peers("n8n-runners-2")')
        )
    return cluster.render_tag(TAG, stubs, roles=roles)


def _docs(texts: dict[str, str]) -> list[dict]:
    return [
        as_object(doc, name)
        for name, text in sorted(texts.items())
        if name != "kustomization.yaml"
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]


@pytest.fixture(scope="module")
def flipped_tag(stubs, tmp_path_factory) -> cluster.RenderedTag:
    return _flip(tmp_path_factory.mktemp("roles"), stubs)


@pytest.fixture(scope="module")
def flipped(flipped_tag) -> list[dict]:
    return _docs(flipped_tag.kinds[VERIFY])


def _job(docs: list[dict]) -> dict:
    (job,) = [doc for doc in docs if doc["kind"] == "Job"]
    return job


def _env_of(job: dict) -> dict[str, str]:
    (container,) = job["spec"]["template"]["spec"]["containers"]
    return {e["name"]: e["value"] for e in container["env"]}


def test_the_flipped_job_dials_the_two_ports_n8n_broker_fences(flipped, flipped_tag):
    """Each isolation leg dials a port `n8n-broker` has a rule for, or a refusal proves nothing."""
    (policy,) = [
        doc
        for doc in _docs(flipped_tag.files)
        if doc["kind"] == "NetworkPolicy" and doc["metadata"]["name"] == "n8n-broker"
    ]
    fenced = {
        int(port["port"])
        for rule in policy["spec"]["ingress"]
        for port in rule["ports"]
    }
    env = _env_of(_job(flipped))
    dialled = {urlsplit(env[leg]).port for leg in ("N8N_WEB_URL", "N8N_BROKER_URL")}
    assert dialled == fenced == {5678, 5679}
    assert {
        urlsplit(env[leg]).hostname for leg in ("N8N_WEB_URL", "N8N_BROKER_URL")
    } == {"n8n.homelab.svc.cluster.local"}
    # A control host that does not resolve still reads as reachable, so the Job cannot catch it.
    assert env["CONTROL_URL"] == "http://traefik.homelab.svc.cluster.local:80/"


def test_a_policy_only_change_renames_the_job(stubs, tmp_path):
    """The policy is what the Job tests, so editing it alone makes Flux run the Job again."""
    names = [
        _job(_docs(_flip(tmp_path / str(n), stubs, edit_policy=edit).kinds[VERIFY]))[
            "metadata"
        ]["name"]
        for n, edit in enumerate((False, True))
    ]
    assert names[0] != names[1]
