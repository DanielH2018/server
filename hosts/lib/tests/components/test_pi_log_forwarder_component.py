"""The rendered `pi-log-forwarder` component: the Pi's rsyslogd that pushes its logs to Loki.

The behaviour cases run the rendered configuration and the shipped helper in a real rsyslogd, with
the Pi's paths moved under a scratch directory and an HTTP server standing in for Loki. They skip
where rsyslogd is not installed. rsyslogd runs from a copy, because Ubuntu's AppArmor profile
attaches to /usr/sbin/rsyslogd and refuses a configuration under a scratch directory.

Run: uv run pytest hosts/lib/tests/components/test_pi_log_forwarder_component.py
"""

import fnmatch
import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import leakguard
import pytest
from _compose_tree import COMPOSE, project_of

from lib.proc_testing import run, write_exec
from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"
CONFIG = "/usr/lib/homelab/homelab-log-forwarder.conf"
PUSH = "/usr/lib/homelab/log-forwarder-push"
CONTAINER_LOGS = "/var/lib/docker/containers"
HOST_LOGS = "/var/log/pi-health"
RSYSLOGD = shutil.which("rsyslogd", path="/usr/sbin:/sbin:/usr/bin")
PARSER = shutil.which("apparmor_parser", path="/usr/sbin:/sbin") or ""
needs_rsyslogd = pytest.mark.skipif(
    RSYSLOGD is None, reason="rsyslogd is not installed"
)
PROXY_LINE = (
    "::1:42702 [22/Dec/2026:07:00:23.965] proxy docker/socket 0/0/0/5/5 {status} 1078 - - "
    '---- 1/1/0/0/0 0/0 "GET /version HTTP/1.1"\n'
)

# One pushed line: its labels, its nanosecond timestamp and its text.
Entry = tuple[dict[str, str], str, str]


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return host_mode.render_host("daniel-pi")


def _text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()


def _container_line(text: str, tag: str | None, when: str) -> str:
    """A json-file log line as dockerd writes one, `<`, `>` and `&` escaped the way Go does."""
    body = json.dumps(text, ensure_ascii=False)
    for char in "<>&":
        body = body.replace(char, f"\\u{ord(char):04x}")
    attrs = f',"attrs":{{"tag":"{tag}"}}' if tag else ""
    return f'{{"log":{body},"stream":"stdout"{attrs},"time":"{when}"}}\n'


class Loki:
    """A push endpoint that answers `statuses` in turn, then 204, and keeps what it accepted."""

    def __init__(self, statuses: list[int]):
        self.answered: list[int] = []
        self.entries: list[Entry] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                status = statuses.pop(0) if statuses else 204
                outer.answered.append(status)
                if status == 204:
                    for stream in json.loads(body)["streams"]:
                        [[stamp, line]] = stream["values"]
                        outer.entries.append((stream["stream"], stamp, line))
                self.send_response(status)
                self.end_headers()

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/loki/api/v1/push"

    def lines(self) -> list[str]:
        return [line for _, _, line in self.entries]


def _wait_for(done: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + 20
    while not done():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.05)


class Pi:
    """The forwarder's files and log directories under a scratch root."""

    def __init__(self, root: Path, package: host_mode.Package):
        self.root = root
        self.loki = Loki([])
        for name in ("state", "containers/abc", "health"):
            (root / name).mkdir(parents=True)
        self.containers = root / "containers/abc/abc-json.log"
        self.health = root / "health/health.log"
        write_exec(root / "push", _text(package, PUSH))
        # A bare `logger` would write to this host's journal.
        (root / "bin").mkdir()
        write_exec(
            root / "bin/logger", f'#!/bin/sh\necho "$*" >> {root / "logger.log"}\n'
        )
        # leakguard stubs `curl`; `start` leaves the configuration no address but loopback.
        curl = shutil.which("curl", path=str(leakguard._state["real_path"]))
        assert curl
        (root / "bin/curl").symlink_to(curl)
        self.config = _text(package, CONFIG)
        self.daemon: subprocess.Popen | None = None

    def start(self, statuses: list[int] | None = None) -> None:
        assert RSYSLOGD
        self.loki = Loki(statuses or [])
        text = re.sub(
            rf"{PUSH} https://\S+?/push",
            f"{self.root / 'push'} {self.loki.url}",
            self.config,
        )
        for live, scratch in (
            ("/var/lib/homelab-log-forwarder", "state"),
            (CONTAINER_LOGS, "containers"),
            (HOST_LOGS, "health"),
        ):
            assert live in text, live
            text = text.replace(live, str(self.root / scratch))
        text, batched = re.subn(
            r'(minDequeueBatchSize\.timeout)="\d+"', r'\1="200"', text
        )
        assert batched == 1
        assert re.findall(r"https?://[^/]+", text) == [
            self.loki.url.partition("/loki")[0]
        ]
        (self.root / "rsyslog.conf").write_text(text)
        binary = self.root / "rsyslogd"
        shutil.copy(RSYSLOGD, binary)
        self.daemon = subprocess.Popen(
            [binary, "-n", "-i", "NONE", "-f", self.root / "rsyslog.conf"],
            env={
                **os.environ,
                "PATH": f"{self.root / 'bin'}:/usr/bin:/bin",
                "LOG_FORWARDER_RETRY_PAUSE": "0.1",
            },
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def stop(self) -> None:
        if self.daemon:
            self.daemon.terminate()
            self.daemon.wait(timeout=30)
            self.daemon = None
        self.loki.server.shutdown()
        self.loki.server.server_close()


@pytest.fixture
def pi(tmp_path, package) -> Iterator[Pi]:
    pi = Pi(tmp_path, package)
    yield pi
    pi.stop()


@needs_rsyslogd
def test_a_container_line_arrives_with_its_text_name_and_docker_time(pi):
    now = datetime.now(UTC).replace(microsecond=0)
    stamp = f"{now:%Y-%m-%dT%H:%M:%S}"
    texts = [
        "plain\n",
        'say "hi" <b> & \\n tab\there\n',
        '{"log":"x","stream":"stderr","attrs":{"tag":"forged"}}\n',
        "café ✓\n",
        "no newline, as in a part of a split line",
        "ends in a backslash and an n \\n",
    ]
    pi.containers.write_text(
        "".join(_container_line(t, "wg-easy", f"{stamp}.12345Z") for t in texts)
    )
    pi.start()
    _wait_for(lambda: len(pi.loki.entries) >= len(texts), "the container lines")
    assert pi.loki.lines() == [t.removesuffix("\n") for t in texts]
    labels, when, _ = pi.loki.entries[0]
    assert labels == {"job": "pi", "machine": "daniel-pi", "container": "wg-easy"}
    assert when == f"{int(now.timestamp())}123450000"


@needs_rsyslogd
def test_untagged_day_old_and_proxy_success_lines_are_dropped_and_a_denial_ships(pi):
    now = datetime.now(UTC)
    stamp = f"{now:%Y-%m-%dT%H:%M:%SZ}"
    old = f"{now - timedelta(days=2):%Y-%m-%dT%H:%M:%SZ}"
    pi.containers.write_text(
        _container_line("untagged\n", None, stamp)
        + _container_line("two days old\n", "autoheal", old)
        + "".join(
            _container_line(PROXY_LINE.format(status=s), "docker-proxy", stamp)
            for s in (200, 204, 403, 503)
        )
        + _container_line(
            PROXY_LINE.format(status=200), "docker-proxy-lifecycle", stamp
        )
    )
    pi.start()
    _wait_for(lambda: len(pi.loki.entries) >= 3, "the lines that ship")
    assert [(e[0]["container"], e[2].split()[5]) for e in pi.loki.entries] == [
        ("docker-proxy", "403"),
        ("docker-proxy", "503"),
        ("docker-proxy-lifecycle", "200"),
    ]


@needs_rsyslogd
def test_a_host_log_line_takes_the_time_it_starts_with_and_its_file_as_a_label(pi):
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=1)
    line = f'{now.isoformat()} daniel-pi pi-sd-health: status=up a "quoted" back\\slash\ttab'
    before = time.time()
    pi.health.write_text(f"{line}\nno time on this one\n")
    pi.start()
    _wait_for(lambda: len(pi.loki.entries) >= 2, "the host lines")
    (labels, when, text), (_, untimed, _) = pi.loki.entries
    assert labels == {
        "job": "syslog",
        "machine": "daniel-pi",
        "filename": str(pi.health),
    }
    assert (when, text) == (f"{int(now.timestamp())}000000000", line)
    assert int(untimed) >= int(before) * 10**9


@needs_rsyslogd
def test_a_refused_push_is_sent_again_until_loki_takes_it(pi):
    """Traefik answers 403 to this host for as long as crowdsec-verify bans it."""
    pi.health.write_text(f"{datetime.now(UTC).isoformat()} h t: held\n")
    pi.start([403, 503])
    _wait_for(lambda: bool(pi.loki.entries), "the retried line")
    assert pi.loki.answered == [403, 503, 204]
    assert [line.split()[-1] for line in pi.loki.lines()] == ["held"]


@needs_rsyslogd
@pytest.mark.parametrize("status", [400, 413, 422])
def test_a_push_loki_can_never_take_is_logged_and_not_sent_again(pi, status):
    pi.health.write_text(f"{datetime.now(UTC).isoformat()} h t: refused\n")
    pi.start([status])
    _wait_for(lambda: pi.loki.answered == [status], "the refused push")
    with pi.health.open("a") as log:
        log.write(f"{datetime.now(UTC).isoformat()} h t: next\n")
    _wait_for(lambda: bool(pi.loki.entries), "the next line")
    assert [line.split()[-1] for line in pi.loki.lines()] == ["next"]
    assert f"HTTP {status}" in (pi.root / "logger.log").read_text()


@needs_rsyslogd
def test_a_restart_resumes_where_the_last_run_stopped(pi):
    pi.health.write_text(f"{datetime.now(UTC).isoformat()} h t: first\n")
    pi.start()
    _wait_for(lambda: bool(pi.loki.entries), "the first line")
    pi.stop()
    with pi.health.open("a") as log:
        log.write(f"{datetime.now(UTC).isoformat()} h t: second\n")
    pi.start()
    _wait_for(lambda: bool(pi.loki.entries), "the second line")
    assert [line.split()[-1] for line in pi.loki.lines()] == ["second"]


def test_the_unit_reads_dockers_logs_without_root_and_ships_enabled(package):
    unit = _text(package, f"{UNITS}/homelab-log-forwarder.service")
    assert f"ExecStart=/usr/sbin/rsyslogd -n -i NONE -f {CONFIG}\n" in unit
    assert "DynamicUser=yes\n" in unit
    assert "AmbientCapabilities=CAP_DAC_READ_SEARCH\n" in unit
    assert "homelab-log-forwarder.service" in package.enable_links()
    assert package.files[PUSH][1] == 0o755
    assert "rsyslog" in package.depends


def test_the_unit_loads_the_profile_it_names_and_the_profile_admits_each_input(package):
    unit = _text(package, f"{UNITS}/homelab-log-forwarder.service")
    [name] = re.findall(r"^AppArmorProfile=(\S+)$", unit, re.M)
    [path] = re.findall(
        r"^ExecStartPre=\+/usr/sbin/apparmor_parser .* (\S+)$", unit, re.M
    )
    profile = _text(package, path)
    assert f"\nprofile {name} " in profile
    inputs = re.findall(r'type="imfile" file="([^"]+)"', _text(package, CONFIG))
    logs = re.findall(r"^  (/\S+\.log) r,$", profile, re.M)
    assert sorted(logs) == sorted(inputs)


@pytest.mark.skipif(not PARSER, reason="needs apparmor_parser")
def test_the_profile_parses(package, tmp_path):
    profile = tmp_path / "profile"
    profile.write_text(_text(package, "/etc/apparmor.d/homelab-log-forwarder"))
    result = run([PARSER, "--skip-kernel-load", "--skip-cache", str(profile)])
    assert result.returncode == 0, result.stderr


def host_globs(config: str) -> list[str]:
    """Each host-log pattern the configuration tails."""
    return re.findall(rf'input\(type="imfile" file="({HOST_LOGS}/[^"]+)"', config)


@pytest.mark.parametrize(
    ("dropin", "variable"),
    [
        (
            "homelab-reconcile.service.d/50-homelab-timing.conf",
            "HOMELAB_RECONCILE_TIMING_LOG",
        ),
        (
            "homelab-reconcile-wait.service.d/50-homelab-timing.conf",
            "HOMELAB_RECONCILE_TIMING_LOG",
        ),
        ("homelab-updater.service.d/50-homelab-log.conf", "HOMELAB_UPDATER_LOG"),
    ],
)
def test_each_host_plane_log_file_is_one_the_forwarder_ships(package, dropin, variable):
    path = re.search(
        rf"^Environment={variable}=(\S+)$", _text(package, f"{UNITS}/{dropin}"), re.M
    )
    [glob] = host_globs(_text(package, CONFIG))
    assert path and fnmatch.fnmatch(path[1], glob)


def untagged(services: dict[str, dict]) -> list[str]:
    """Each service whose json-file tag is not its own name, so its lines are lost or misnamed."""
    return sorted(
        name
        for name, service in services.items()
        if service.get("logging") != {"driver": "json-file", "options": {"tag": name}}
    )


def test_every_pi_container_tags_its_log_with_its_name_is_clean(package):
    services = project_of(package)["services"]
    assert {"docker-proxy-lifecycle", "wg-easy"} <= set(services)
    assert untagged(services) == [], f"set logging.options.tag under {COMPOSE}"


def test_a_pi_container_with_no_log_tag_or_anothers_is_flagged():
    tagged = {"logging": {"driver": "json-file", "options": {"tag": "a"}}}
    assert untagged({"a": tagged, "b": tagged, "c": {}}) == ["b", "c"]
