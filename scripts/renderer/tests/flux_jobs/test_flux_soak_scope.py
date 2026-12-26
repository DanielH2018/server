"""The soak Job script's alert leg, scope, connection and revision check.

Each case is D5's step 16 (D5.3b1), with the red half the plan names. `_soak_world.World` is
the promotion every case starts from.

Run: uv run pytest scripts/renderer/tests/flux_jobs/test_flux_soak_scope.py
"""

import http.server
import json
import socket
import threading

import pytest

import flux_soak
from _soak_world import OTHER, R, T0, World, alert, answered, iso, run


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("HOSTNAME", "soak-abc-x1")
    return World()


# Step 16: alerts.


@pytest.mark.parametrize(
    ("labels", "active", "fails"),
    [
        (alert(), T0 - 60, False),
        (alert(), T0 + 60, True),
        (alert(severity="warning", verify="true"), T0 + 60, True),
        (alert(shadow="true"), T0 + 60, False),
        (alert(soak="false"), T0 + 60, False),
        (alert(alertname="Watchdog"), T0 + 60, False),
    ],
    ids=[
        "critical-before-t0",
        "critical-after-t0",
        "verify-warning",
        "shadow",
        "soak-false",
        "watchdog",
    ],
)
def test_an_alert_fails_only_when_critical_or_verify_and_active_after_t0(
    world, tmp_path, labels, active, fails
):
    world.alerts = [(labels, active)]
    assert run(world, tmp_path)[0] == int(fails)


def test_a_critical_alert_still_pending_after_t0_passes(world, tmp_path):
    # The red half: ALERTS_FOR_STATE alone lists a pending alert beside the firing ones.
    world.pending_alerts = [(alert(), T0 + 60)]
    assert run(world, tmp_path) == (0, "")


@pytest.mark.parametrize("state", ["firing", "pending"])
@pytest.mark.parametrize(("restarted", "code"), [(T0 + 70, 0), (T0 - 600, 1)])
def test_an_alert_active_at_t0_reactivated_by_a_prometheus_restart_passes(
    world, tmp_path, restarted, code, state
):
    # The red half: with Prometheus up since before T0, the same activeAt is a new alert.
    world.prometheus_started = restarted
    world.alerts = [(alert(alertname="AlertmanagerNotificationsFailing"), T0 + 80)]
    world.active_at_t0 = [(alert(alertname="AlertmanagerNotificationsFailing"), state)]
    assert run(world, tmp_path)[0] == code


def test_an_alert_active_before_t0_is_reported_and_one_after_it_fails(
    world, tmp_path, capsys
):
    world.alerts = [
        (alert(alertname="Old"), T0 - 60),
        (alert(alertname="New"), T0 + 60),
    ]
    assert run(world, tmp_path) == (1, "failed-services: authelia\n")
    lines = capsys.readouterr().err.splitlines()
    assert lines == [
        "soak: advisory: authelia: alert Old was active before R",
        "soak: authelia: alert New fired after T0",
    ]


# Step 16: the scope.


def test_an_alert_outside_the_changed_set_passes(world, tmp_path):
    world.alerts = [(alert(service="sonarr"), T0 + 60)]
    assert run(world, tmp_path) == (0, "")


@pytest.mark.parametrize(
    "break_base",
    [
        lambda w: setattr(w, "base_verified", False),
        lambda w: setattr(w, "base_revision", R),
        lambda w: setattr(w, "old", "not a digests file"),
    ],
    ids=["unverified", "base-names-r", "malformed"],
)
def test_a_base_that_cannot_be_used_widens_the_scope_to_the_fleet(
    world, tmp_path, break_base
):
    # The red half of the case above: a soak that ignored the scope would pass both or fail both.
    world.alerts = [(alert(service="sonarr"), T0 + 60)]
    break_base(world)
    assert run(world, tmp_path) == (1, "failed-services: sonarr\n")


def test_an_empty_changed_set_exits_0_at_once(world, tmp_path):
    world.new = world.old
    assert run(world, tmp_path) == (0, "")
    assert world.sleeps == []
    assert not any(path.endswith("/pods") for path in world.reads_of)


# Step 16: the connection and the revision.


def test_a_first_connection_refused_twice_then_answered_passes(tmp_path):
    # A real socket: the port refuses until the second retry's sleep starts a server on it.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    sleeps, servers = [], []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            servers.append(http.server.HTTPServer(("127.0.0.1", port), _Runtimeinfo))
            threading.Thread(target=servers[0].handle_request, daemon=True).start()

    token = tmp_path / "token"
    token.write_text("t")
    reads = flux_soak.live_reads(f"http://127.0.0.1:{port}", str(token), sleep=sleep)
    try:
        assert reads.prometheus_start() == T0
        assert len(sleeps) == 2
    finally:
        for server in servers:
            server.server_close()


class _Runtimeinfo(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"data": {"startTime": iso(T0)}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


@pytest.mark.parametrize(
    ("answer", "is_transient"),
    [
        ("503", True),
        ("429", True),
        ("reset", True),
        ("cut", True),
        ("200", True),
        ("403", False),
    ],
    ids=["503", "429", "reset", "cut-off", "empty-body", "403"],
)
def test_only_an_answer_a_later_read_may_better_reads_as_transient(
    tmp_path, answer, is_transient
):
    error = answered(tmp_path, answer)
    assert isinstance(error, flux_soak.TransientError) is is_transient


def _read(tmp_path, read: str, body: object):
    """What `live_reads` returns when a real server answers every GET with `body`."""
    payload = json.dumps(body).encode()

    class Body(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Body)
    threading.Thread(target=server.handle_request, daemon=True).start()
    token = tmp_path / "token"
    token.write_text("t")
    reads = flux_soak.live_reads(f"http://127.0.0.1:{server.server_port}", str(token))
    try:
        return reads.query("up", None) if read == "query" else reads.prometheus_start()
    finally:
        server.server_close()


@pytest.mark.parametrize(
    ("read", "body"),
    [
        ("query", {"status": "success", "data": None}),
        ("query", {"status": "success", "data": {"result": None}}),
        ("start", {"data": None}),
        ("start", {"data": {"startTime": None}}),
    ],
    ids=["query-null-data", "query-null-result", "start-null-data", "start-null-time"],
)
def test_a_null_prometheus_answer_is_a_final_soak_error(tmp_path, read, body):
    with pytest.raises(flux_soak.SoakError, match=r"data|result") as raised:
        _read(tmp_path, read, body)
    assert not isinstance(raised.value, flux_soak.TransientError)


def test_a_query_answer_without_a_result_reads_as_no_series(tmp_path):
    assert _read(tmp_path, "query", {"status": "success", "data": {}}) == []


@pytest.mark.parametrize(("named", "code"), [(R, 0), (OTHER, 1)])
def test_the_revision_check_reads_the_origin_key(world, tmp_path, named, code):
    # The red half: `artifact.revision` is `prod@sha256:...`, so a check on it fails both.
    world.homelab_revision = named
    world.new = world.old
    result = run(world, tmp_path)
    assert result[0] == code
    assert (OTHER in result[1]) == bool(code)
