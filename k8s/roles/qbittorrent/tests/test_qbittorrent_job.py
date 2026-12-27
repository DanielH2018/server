"""qbittorrent's Flux Jobs: each check fails its broken case, the apply is safe to re-run.

The script tests run `qbittorrent_job.main` against a stateful local stand-in for the WebUI,
which also echoes a fixed address as the egress service does. The render tests render a copy
of the role, so a test can edit the copy and leave the tree alone. ADR-0020 records the decision.

Run: uv run pytest k8s/roles/qbittorrent/tests/test_qbittorrent_job.py
"""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest

import qbittorrent_job
from _helpers import rotate_secret
from _role_copy import env_of, manifest_docs, render_role, render_role_copy
from lib.repo_paths import BUILDER_FILE
from renderer.renderer_lib import cluster
from lib.tag_kinds import VERIFY

TAG = "qbittorrent"
COOKIE = "QBT_SID_8080=s3ss10n"
NODE_ADDRESS = "203.0.113.7"
TUNNEL_ADDRESS = "198.51.100.20"


class FakeWebUI:
    """The state the stand-in serves: preferences, the external address, and what was asked."""

    def __init__(self, prefs: dict, external: str = TUNNEL_ADDRESS):
        self.prefs = dict(prefs)
        self.external = external
        self.url = ""
        self.logins = 0
        self.writes: list[dict] = []
        # Keys setPreferences accepts with a 200 and does not store.
        self.ignored: set[str] = set()


def _serve(state: FakeWebUI) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: str = "", cookie: str = "") -> None:
            data = body.encode()
            self.send_response(status)
            if cookie:
                self.send_header("Set-Cookie", f"{cookie}; HttpOnly; path=/")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authed(self) -> bool:
            return self.headers.get("Cookie") == COOKIE

        def do_GET(self):
            if self.path == "/ip":
                self._send(200, NODE_ADDRESS + "\n")
            elif self.path == "/":
                self._send(200, "<html></html>")
            elif not self._authed():
                self._send(403, "Forbidden")
            elif self.path == "/api/v2/app/preferences":
                self._send(200, json.dumps(state.prefs))
            elif self.path == "/api/v2/transfer/info":
                self._send(
                    200, json.dumps({"last_external_address_v4": state.external})
                )
            else:
                self._send(404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            fields = parse_qs(self.rfile.read(length).decode())
            if self.path == "/api/v2/auth/login":
                state.logins += 1
                if fields == {"username": ["admin"], "password": ["hunter2"]}:
                    self._send(204, cookie=COOKIE)
                else:
                    self._send(200, "Fails.")
            elif self.path == "/api/v2/app/setPreferences" and self._authed():
                values = json.loads(fields["json"][0])
                state.writes.append(values)
                state.prefs.update(
                    {k: v for k, v in values.items() if k not in state.ignored}
                )
                self._send(200)
            else:
                self._send(403, "Forbidden")

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    ).start()
    return server


@pytest.fixture
def webui():
    state = FakeWebUI(qbittorrent_job.DESIRED)
    server = _serve(state)
    state.url = f"http://127.0.0.1:{server.server_address[1]}"
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture
def cache(tmp_path):
    (tmp_path / "wireguard-mullvad.tar.xz").write_text("")
    return tmp_path


def _env(webui, job="verify", cache=None, credentials="admin\nhunter2") -> dict:
    return {
        "QBT_JOB": job,
        "QBT_URL": webui.url,
        "QBT_CREDENTIALS": credentials,
        "EGRESS_URL": f"{webui.url}/ip",
        "MODCACHE_DIR": str(cache),
    }


def test_a_tunnelled_pod_with_a_cached_mod_passes(webui, cache, capsys):
    assert qbittorrent_job.main([], _env(webui, cache=cache)) == 0
    out = capsys.readouterr().out
    assert "reach ok" in out
    assert "modcache ok: wireguard-mullvad.tar.xz" in out
    assert (
        f"qBittorrent presents {TUNNEL_ADDRESS}, this node presents {NODE_ADDRESS}"
        in out
    )


def test_traffic_leaving_in_the_clear_fails_the_job(webui, cache, capsys):
    webui.external = NODE_ADDRESS
    assert qbittorrent_job.main([], _env(webui, cache=cache)) == 1
    assert "LEAVING IN THE CLEAR" in capsys.readouterr().err


def test_no_external_address_within_the_wait_fails_the_tunnel_check(webui):
    # fact: k8s/roles/qbittorrent/CLAUDE.md#The Flux Jobs of `builder.py:verify`
    webui.external = ""
    ui = qbittorrent_job.WebUI(webui.url)
    ui.login("admin", "hunter2")
    with pytest.raises(qbittorrent_job.Failed, match="no external address within 10s"):
        qbittorrent_job.tunnel(
            ui,
            f"{webui.url}/ip",
            wait_seconds=10,
            sleep=lambda _: None,
            clock=iter(range(99)).__next__,
        )


def test_a_refused_webui_fails_the_reach_check():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    ui = qbittorrent_job.WebUI(f"http://127.0.0.1:{port}")
    with pytest.raises(qbittorrent_job.Failed, match="kill-switch has eaten"):
        qbittorrent_job.reach(ui, retry_seconds=0)


def test_a_modcache_with_no_tarball_fails_the_job(webui, tmp_path, capsys):
    (tmp_path / "wireguard-mullvad.lock").write_text("")
    assert qbittorrent_job.main([], _env(webui, cache=tmp_path)) == 1
    assert "holds no mod tarball" in capsys.readouterr().err


def test_a_modcache_lock_beside_a_tarball_warns_and_passes(cache):
    # fact: k8s/roles/qbittorrent/CLAUDE.md#The modcache, and the lock file it can leave behind
    (cache / "wireguard-mullvad.lock").write_text("")
    lines = qbittorrent_job.modcache(str(cache))
    assert lines[1].startswith(
        "WARNING: a modcache lock is present (wireguard-mullvad.lock)"
    )


def test_a_rejected_login_fails_the_job_after_one_attempt(webui, cache, capsys):
    env = _env(webui, cache=cache, credentials="admin\nwrong")
    assert qbittorrent_job.main([], env) == 1
    assert "login failed: Fails." in capsys.readouterr().err
    assert webui.logins == 1


def test_a_second_apply_writes_nothing(webui, capsys):
    """The `homelab/rerun-safe` test: a second run of the mutation Job writes no preference."""
    # fact: k8s/roles/qbittorrent/CLAUDE.md#The Flux Jobs of `builder.py:verify`
    webui.prefs |= {"connection_speed": 30, "preallocate_all": False}
    env = _env(webui, job="apply-prefs")
    assert qbittorrent_job.main([], env) == 0
    assert webui.writes == [{"connection_speed": 100, "preallocate_all": True}]
    assert qbittorrent_job.main([], env) == 0
    assert len(webui.writes) == 1
    out = capsys.readouterr().out
    assert (
        f"{len(qbittorrent_job.DESIRED)} preferences already match; nothing to do"
        in out
    )


def test_an_ignored_write_fails_the_apply(webui, capsys):
    """setPreferences answers 200 for a key it ignores, so only the read-back can fail."""
    webui.prefs |= {"hashing_threads": 1}
    webui.ignored = {"hashing_threads"}
    assert qbittorrent_job.main([], _env(webui, job="apply-prefs")) == 1
    assert "NOT APPLIED: hashing_threads" in capsys.readouterr().err


@pytest.fixture(scope="module")
def flipped_tag() -> cluster.RenderedTag:
    return render_role(TAG)


@pytest.fixture(scope="module")
def flipped(flipped_tag) -> list[dict]:
    return manifest_docs(flipped_tag.kinds[VERIFY])


def _jobs(docs: list[dict]) -> dict[str, dict]:
    return {
        doc["metadata"]["annotations"]["homelab/job-kind"]: doc
        for doc in docs
        if doc["kind"] == "Job"
    }


def test_qbittorrents_fence_admits_both_job_pods_on_the_webui_port(
    flipped, flipped_tag
):
    """The caller census: each Job dials the WebUI, which the role-owned fence guards."""
    # fact: k8s/roles/qbittorrent/CLAUDE.md#The Flux Jobs of `builder.py:verify`
    (policy,) = [
        doc
        for doc in manifest_docs(flipped_tag.files)
        if doc["kind"] == "NetworkPolicy"
    ]
    admitted = {
        (peer["podSelector"]["matchLabels"]["app"], int(port["port"]))
        for rule in policy["spec"]["ingress"]
        for peer in rule.get("from") or []
        if "matchLabels" in (peer.get("podSelector") or {})
        for port in rule["ports"]
    }
    assert sorted(_jobs(flipped)) == ["mutation", "verify"]
    for job in _jobs(flipped).values():
        app = job["spec"]["template"]["metadata"]["labels"]["app"]
        assert (app, 8080) in admitted, app


def test_the_verify_job_mounts_the_sidecars_modcache_from_the_config_claim(
    flipped, flipped_tag
):
    """The Job reads the cache where the sidecar writes it, so a tarball there is on the volume."""
    # fact: k8s/roles/qbittorrent/CLAUDE.md#The Flux Jobs of `builder.py:verify`
    (deployment,) = [
        doc for doc in manifest_docs(flipped_tag.files) if doc["kind"] == "Deployment"
    ]

    def modcache_source(pod: dict, container: str) -> tuple[str, str]:
        claims = {
            v["name"]: v["persistentVolumeClaim"]["claimName"]
            for v in pod["volumes"]
            if "persistentVolumeClaim" in v
        }
        (mount,) = [
            m
            for c in [*pod.get("initContainers", []), *pod["containers"]]
            if c["name"] == container
            for m in c["volumeMounts"]
            if m["mountPath"] == "/modcache"
        ]
        return claims[mount["name"]], mount["subPath"]

    job_pod = _jobs(flipped)["verify"]["spec"]["template"]["spec"]
    sidecar = modcache_source(deployment["spec"]["template"]["spec"], "wireguard")
    assert sidecar == ("qbittorrent-config", "modcache")
    assert modcache_source(job_pod, "verify") == sidecar


def _roll_digests(flipped_docs: list[dict]) -> set[str]:
    """The `QBITTORRENT_ROLL_DIGEST8` each flipped Job carries."""
    return {
        env_of(job)["QBITTORRENT_ROLL_DIGEST8"] for job in _jobs(flipped_docs).values()
    }


def _verify_docs_of_a_copy(tree, edit=None) -> list[dict]:
    return manifest_docs(render_role_copy(tree, TAG, edit).kinds[VERIFY])


def _edit_netns_reset(role) -> None:
    script = role / "files" / "netns-reset.sh"
    script.write_text(script.read_text() + "# a reset-only edit\n")


def _rotate_the_wireguard_key(role) -> None:
    rotate_secret(role.parents[2], "wireguard_interface_private_key")


def _add_a_field_to_the_key_secret(role) -> None:
    path = role / BUILDER_FILE
    old = '{"key": "wireguard_interface_private_key"}'
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, old.replace("}", ', "key2": "mullvad_account"}')))


@pytest.mark.parametrize(
    "edit",
    [_edit_netns_reset, _rotate_the_wireguard_key, _add_a_field_to_the_key_secret],
    ids=["netns-reset", "rotation", "secret-key"],
)
def test_a_change_that_rolls_the_pod_renames_both_jobs(edit, tmp_path):
    """Each rolls qbittorrent through `checksum/restart` and leaves the Deployment's text alone."""
    # fact: k8s/roles/qbittorrent/CLAUDE.md#Throughput settings live on the PVC, not in this role
    before = _verify_docs_of_a_copy(tmp_path / "a")
    after = _verify_docs_of_a_copy(tmp_path / "b", edit)
    assert len(_roll_digests(before)) == 1
    assert _roll_digests(before) != _roll_digests(after)
    names = {doc["metadata"]["name"] for doc in before if doc["kind"] == "Job"}
    assert names.isdisjoint(
        doc["metadata"]["name"] for doc in after if doc["kind"] == "Job"
    )
