"""netpol-baseline's verify Job: its script fails each way the probe did.

The script tests run `netpol_baseline_verify` against local ports: an HTTP server stands in for
a port that answers, a raw TCP server for a non-HTTP port that accepts, and a port nothing
listens on for one the fence refuses. The render tests render the tag as Flux receives it.
ADR-0020 records the decision.

Run: uv run pytest k8s/roles/netpol-baseline/tests/test_netpol_baseline_verify.py
"""

import contextlib
import copy
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from _k8s_render import host_context, pod_template, rendered_docs
from _netpol_baseline_render import TAG, env_of, verify_docs
from _netpol_peers import matches, may_admit
from _role_copy import manifest_docs, only_job, render_role_copy

import flux_job_verify
import netpol_baseline_verify as verify
from lib.render_guard import load_yaml
from lib.repo_paths import K8S_ROLES
from lib.tag_kinds import VERIFY
from renderer.renderer_lib.pod_names import WORKLOAD_KINDS
from renderer.template_filters.scrape_jobs import entry_port

VERIFY_LABELS = {"app": "netpol-baseline-verify", "netpol-probe": "control"}


def _serve(status=200, location=None):
    """A local server that answers every GET and OPTIONS with `status`, and `location` if given."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_OPTIONS = do_GET

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    ).start()
    return server


def _url(server) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}/"


@pytest.fixture
def servers():
    started = []

    def start(status=200, location=None):
        started.append(_serve(status, location))
        return _url(started[-1])

    yield start
    for server in started:
        server.shutdown()
        server.server_close()


@contextlib.contextmanager
def _closed_port():
    """Yield a local port nothing listens on, so a connect to it is refused.

    The socket stays bound, without listening, until the block exits. Linux refuses a connect
    to a bound port that is not listening, and no other socket can bind it meanwhile. A
    released port can be handed to a stand-in server, in this test or in another xdist worker,
    and a refused row then reads an answer.
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        yield sock.getsockname()[1]


@pytest.fixture
def closed_url():
    with _closed_port() as port:
        yield f"http://127.0.0.1:{port}/"


@pytest.fixture
def mqtt_url():
    """A port that accepts and answers with bytes that are no HTTP, as mosquitto or nut would."""
    listener = socket.create_server(("127.0.0.1", 0))

    def accept():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            with conn:
                conn.recv(1024)
                conn.sendall(b"\x20\x02\x00\x05")

    threading.Thread(target=accept, daemon=True).start()
    yield f"http://127.0.0.1:{listener.getsockname()[1]}/"
    listener.close()


def _row(url, expect="refused"):
    return {
        "url": url,
        "expect": expect,
        "policy": "networkpolicy-x.yaml.j2",
        "hint": "HINT",
    }


def _env(servers, closed_url, rows=None, **over) -> dict[str, str]:
    env = {
        "NETPOL_VERIFY_STAGE": "legs",
        "CONTROL_URL": servers(),
        "SENTINEL_URL": servers(),
        "LIVENESS_URL": servers(),
        "TARGETS": json.dumps(rows if rows is not None else [_row(closed_url)]),
        "DNS_NAMES": "localhost",
    }
    return {**env, **over}


def _legs(env):
    """The legs with no retries, and the DNS leg dialling a closed port rather than this host's 53."""
    with _closed_port() as port:
        return verify.legs(
            env, control_retry_seconds=0, sentinel_retry_seconds=0, dns_port=port
        )


def test_a_fenced_cluster_passes(servers, closed_url):
    rows = [_row(closed_url), _row(servers(), expect="open")]
    out = "\n".join(_legs(_env(servers, closed_url, rows)))
    for line in (
        "control ok",
        "sentinel control ok",
        "liveness ok",
        "isolated:",
        "open port ok",
        "dns ok: pihole answered localhost",
    ):
        assert line in out


@pytest.mark.parametrize("status", [200, 404], ids=["ok", "error-status"])
def test_an_http_answer_on_a_refused_row_fails(servers, closed_url, status):
    """Any answer is a connection the target accepted, an HTTP error status included."""
    env = _env(servers, closed_url, [_row(servers(status))])
    with pytest.raises(flux_job_verify.Failed, match=r"POLICY NOT ENFORCED.*HINT"):
        _legs(env)


@pytest.mark.parametrize("status", [301, 302, 307])
def test_a_redirect_to_a_refusing_address_fails_a_refused_row(
    servers, closed_url, status
):
    """The target accepted the connection; where its redirect points proves nothing."""
    env = _env(servers, closed_url, [_row(servers(status, location=closed_url))])
    with pytest.raises(flux_job_verify.Failed, match="POLICY NOT ENFORCED"):
        _legs(env)


def test_a_non_http_accept_on_a_refused_row_fails(servers, closed_url, mqtt_url):
    """mosquitto and nut answer an HTTP request with a protocol error, which still is an accept."""
    with pytest.raises(flux_job_verify.Failed, match="POLICY NOT ENFORCED"):
        _legs(_env(servers, closed_url, [_row(mqtt_url)]))


def test_a_refused_row_that_fails_on_dns_fails(servers, closed_url):
    """A lookup failure is no refusal, so it proves nothing about the policy."""
    env = _env(servers, closed_url, [_row("http://sonarr.invalid:8989/")])
    with pytest.raises(
        flux_job_verify.Failed, match=r"no refusal from http://sonarr\.invalid"
    ):
        _legs(env)


@pytest.mark.parametrize(
    ("leg", "message"),
    [("CONTROL_URL", "CONTROL FAILED"), ("SENTINEL_URL", "SENTINEL CONTROL FAILED")],
)
def test_a_refused_control_fails(servers, closed_url, leg, message):
    """Without the controls, every refusal below them could be a pod with no network."""
    with pytest.raises(flux_job_verify.Failed, match=message):
        _legs(_env(servers, closed_url, **{leg: closed_url}))


def test_a_liveness_error_status_fails(servers, closed_url):
    """littlelink must serve the page; an answer from traefik alone is not enough."""
    with pytest.raises(flux_job_verify.Failed, match="LIVENESS FAILED"):
        _legs(_env(servers, closed_url, LIVENESS_URL=servers(502)))


def test_an_unresolved_dns_name_fails(servers, closed_url):
    env = _env(servers, closed_url, DNS_NAMES="daniel-pi0.invalid.,daniel-pi0.invalid")
    with pytest.raises(flux_job_verify.Failed, match="DNS FAILED"):
        _legs(env)


def test_the_lever_off_legs_are_skipped(servers, closed_url):
    """With the homelab lever off the Job leaves both variables empty, and neither leg runs."""
    env = _env(servers, closed_url, LIVENESS_URL="", DNS_NAMES="")
    lines = _legs(env)
    assert len(lines) == 3
    assert not any(line.startswith(("liveness", "dns")) for line in lines)


def _slices(*endpoints):
    return {"items": [{"endpoints": list(endpoints) or None}]}


GATE_ROWS = [
    {"service": "sonarr", "namespace": "homelab", "plane": "homelab"},
    {"service": "loki", "namespace": "observability", "plane": "observability"},
]


@pytest.mark.parametrize(
    "slices",
    [
        _slices(),
        _slices({"conditions": {"ready": False}}),
        _slices({"conditions": {}}),
        _slices({"conditions": {"ready": True, "terminating": True}}),
        {"items": []},
    ],
    ids=["null-endpoints", "not-ready", "no-condition", "terminating", "no-slice"],
)
def test_the_gate_fails_a_target_with_no_ready_endpoint(slices):
    def get(path):
        if "service-name%3Dloki" in path:
            return slices
        return _slices({"conditions": {"ready": True}})

    with pytest.raises(
        flux_job_verify.Failed, match=r"no ready endpoint for loki \(observability\)"
    ):
        verify.gate(GATE_ROWS, get)


@pytest.fixture(scope="module")
def flipped() -> list[dict]:
    """The `netpol-baseline-verify` documents the tree renders."""
    return verify_docs()


def test_the_flipped_job_carries_the_whole_target_table(flipped):
    """The gate reads every active row; the legs dial each row with an `expect`."""
    pod = only_job(flipped)["spec"]["template"]["spec"]
    (gate,), (legs,) = pod["initContainers"], pod["containers"]
    gate_env, legs_env = env_of(gate), env_of(legs)
    gated = {row["service"] for row in json.loads(gate_env["GATE_TARGETS"])}
    assert {
        "littlelink",
        "prometheus",
        "grafana",
        "source-controller",
        "speedtest",
    } <= gated
    dialled = {row["url"]: row["expect"] for row in json.loads(legs_env["TARGETS"])}
    assert dialled["http://littlelink.homelab.svc.cluster.local:3000/"] == "refused"
    assert dialled["http://loki.observability.svc.cluster.local:3100/"] == "refused"
    # The flux-system rows dial the Service port, not the pod port the fence names.
    assert (
        dialled["http://source-controller.flux-system.svc.cluster.local:80/"]
        == "refused"
    )
    assert not any("grafana" in url or "speedtest" in url for url in dialled)
    assert gate_env["SSL_CERT_FILE"].endswith("serviceaccount/ca.crt")
    assert "SSL_CERT_FILE" not in legs_env
    assert legs_env["LIVENESS_URL"].startswith("https://www.local.")
    assert legs_env["DNS_NAMES"] == "daniel-pi0.lan.,daniel-pi0.lan"
    assert pod["serviceAccountName"] == "netpol-baseline-verify"
    labels = only_job(flipped)["spec"]["template"]["metadata"]["labels"]
    assert labels == {"app": "netpol-baseline-verify", "netpol-probe": "control"}


def test_the_homelab_lever_off_drops_its_rows_and_legs():
    docs = verify_docs({"netpol_baseline_enforced": False})
    legs_env = env_of(only_job(docs)["spec"]["template"]["spec"]["containers"][0])
    assert legs_env["LIVENESS_URL"] == "" and legs_env["DNS_NAMES"] == ""
    assert not any(".homelab." in row["url"] for row in json.loads(legs_env["TARGETS"]))


def test_the_roles_grant_only_lists(flipped):
    """EndpointSlices everywhere the table dials; pods only where a baseline exempts."""
    slices = {
        "apiGroups": ["discovery.k8s.io"],
        "resources": ["endpointslices"],
        "verbs": ["list"],
    }
    pods = {"apiGroups": [""], "resources": ["pods"], "verbs": ["list"]}
    roles = {
        r["metadata"]["namespace"]: r["rules"] for r in flipped if r["kind"] == "Role"
    }
    assert roles == {
        "flux-system": [slices],
        "homelab": [slices, pods],
        "observability": [slices, pods],
    }


@pytest.mark.parametrize(
    "variable",
    ["netpol_baseline_node_cidrs", "netpol_baseline_obs_node_cidrs"],
    ids=["homelab", "observability"],
)
def test_a_policy_change_renames_the_job(variable):
    """A policy the digest leaves out would change without Flux re-running the Job."""
    names = [
        only_job(verify_docs({variable: cidrs}))["metadata"]["name"]
        for cidrs in (["10.42.0.1/32"], ["10.42.0.2/32"])
    ]
    assert names[0] != names[1]


def test_a_new_k3s_version_renames_the_job(tmp_path):
    """k3s enforces the policies, so the Job has to run again after an upgrade."""

    def job_name(version: str) -> str:
        def pin(role):
            defaults = role.parent / "system-upgrade" / "defaults" / "main.yml"
            defaults.parent.mkdir(parents=True)
            defaults.write_text(f"k3s_version: {version}\n")

        rendered = render_role_copy(tmp_path / version, TAG, pin)
        return only_job(manifest_docs(rendered.kinds[VERIFY]))["metadata"]["name"]

    assert job_name("v1.2.3") != job_name("v1.2.4")


def _probe_port(row: dict) -> int:
    """The pod port the row's fence covers, as `probe_rows` resolves it."""
    return row.get("port") or entry_port(host_context()["services"], row["service"])


def _admitting(row: dict, docs: list[dict]) -> list[str]:
    """Each policy that may admit the verify pod on the row's port.

    Raises:
        AssertionError: No policy selects the row's pods, so nothing fences them.
    """
    namespace = {"observability": "observability", "flux-system": "flux-system"}.get(
        row["plane"], "homelab"
    )
    here = [d for d in docs if d["metadata"].get("namespace") == namespace]
    (service,) = [
        d
        for d in here
        if d["kind"] == "Service" and d["metadata"]["name"] == row["service"]
    ]
    selector = {"matchLabels": service["spec"]["selector"]}
    pods = [
        labels
        for d in here
        if d["kind"] in WORKLOAD_KINDS
        and matches(selector, labels := pod_template(d)["metadata"]["labels"])
    ]
    assert pods, f"no workload renders the pods behind {row['service']}"
    context = host_context()
    nodes = {*context["k3s_cni0_gateways"], *context["k3s_flannel_node_ips"]}
    nodes = {address.partition("/")[0] for address in nodes}
    found = []
    for labels in pods:
        fences = [
            d
            for d in here
            if d["kind"] == "NetworkPolicy"
            and "Ingress" in d["spec"].get("policyTypes", ["Ingress"])
            and matches(d["spec"]["podSelector"], labels)
        ]
        assert fences, f"no policy selects {row['service']}"
        found += [
            d["metadata"]["name"]
            for d in fences
            if may_admit(d, _probe_port(row), "homelab", VERIFY_LABELS, nodes)
        ]
    return found


@pytest.fixture(scope="module")
def cluster_docs() -> list[dict]:
    return [doc for _role, _tpl, doc in rendered_docs()]


def test_every_refused_row_has_a_fence_that_refuses_the_verify_pod(cluster_docs):
    """A refused row over an open fence would fail the Job on every deploy."""
    # fact: k8s/roles/netpol-baseline/CLAUDE.md#Notable
    pod = pod_template(only_job(verify_docs()))["metadata"]["labels"]
    assert pod == VERIFY_LABELS
    rows = [
        row
        for row in load_yaml(K8S_ROLES / "netpol-baseline/defaults/main.yml")[
            "netpol_baseline_probe_targets"
        ]
        if row.get("expect") == "refused"
    ]
    exempt = {"n8n", "headlamp", "flaresolverr", "karakeep-chrome", "zot"}
    assert exempt <= {row["service"] for row in rows}
    assert {
        (row["service"], _probe_port(row)): names
        for row in rows
        if (names := _admitting(row, cluster_docs))
    } == {}


@pytest.mark.parametrize(
    "rule",
    [
        {"ports": [{"port": 8191}]},
        {"from": [{"podSelector": {}}], "ports": [{"port": 8191}]},
        {"from": [{"ipBlock": {"cidr": "10.42.0.0/16"}}]},
        {
            "from": [{"podSelector": {"matchLabels": {"app": VERIFY_LABELS["app"]}}}],
            "ports": [{"port": 8191}],
        },
    ],
    ids=["no-caller-list", "every-pod", "pod-range-on-every-port", "the-job-itself"],
)
def test_a_fence_that_opens_the_port_is_flagged(cluster_docs, rule):
    docs = copy.deepcopy(cluster_docs)
    (fence,) = [
        d
        for d in docs
        if d["kind"] == "NetworkPolicy"
        and d["metadata"]["name"] == "flaresolverr"
        and "Ingress" in d["spec"]["policyTypes"]
    ]
    fence["spec"]["ingress"] = [rule]
    row = {"service": "flaresolverr", "plane": "homelab", "port": 8191}
    assert _admitting(row, docs) == ["flaresolverr"]
