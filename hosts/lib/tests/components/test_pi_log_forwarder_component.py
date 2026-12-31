"""The rendered `pi-log-forwarder` component: the Pi's rsyslogd that pushes its logs to Loki.

The behaviour cases run the rendered configuration and the shipped helper in a real rsyslogd, with
the Pi's paths moved under a scratch directory, an HTTP server standing in for Loki and files
standing in for the journal. They skip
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

import _host_packages
import leakguard
import pytest

from lib import yaml_fast
from lib.json_types import as_object, as_object_list
from lib.proc_testing import write_exec
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"
CONFIG = "/usr/lib/homelab/homelab-log-forwarder.conf"
PUSH = "/usr/lib/homelab/log-forwarder-push"
HOST_LOGS = "/var/log/pi-health"
AUDIT_LOGS = "/var/log/audit"
RULES = REPO / "k8s/roles/loki-homelab/files/rules/homelab-logs.yaml"
RSYSLOGD = shutil.which("rsyslogd", path="/usr/sbin:/sbin:/usr/bin")
needs_rsyslogd = pytest.mark.skipif(
    RSYSLOGD is None, reason="rsyslogd is not installed"
)
# One pushed line: its labels, its nanosecond timestamp and its text.
Entry = tuple[dict[str, str], str, str]


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return _host_packages.package("daniel-pi0")


def _text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()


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
        threading.Thread(
            target=self.server.serve_forever, args=(0.01,), daemon=True
        ).start()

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
        for name in ("state", "health", "audit", "journal"):
            (root / name).mkdir(parents=True)
        self.health = root / "health/health.log"
        self.audit = root / "audit/audit.log"
        self.journal = root / "journal"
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

    def start(self, statuses: list[int] | None = None, mark_every: int = 1800) -> None:
        assert RSYSLOGD
        self.loki = Loki(statuses or [])
        text = re.sub(
            rf"{PUSH} https://\S+?/push",
            f"{self.root / 'push'} {self.loki.url}",
            self.config,
        )
        for live, scratch in (
            ("/var/lib/homelab-log-forwarder", "state"),
            (HOST_LOGS, "health"),
            (AUDIT_LOGS, "audit"),
        ):
            assert live in text, live
            text = text.replace(live, str(self.root / scratch))
        text, batched = re.subn(
            r'(minDequeueBatchSize\.timeout)="\d+"', r'\1="200"', text
        )
        assert batched == 1
        # Its own messages stay out of this host's system log, and out of what it ships.
        for setting, changed in (
            ("global(", 'global(processInternalMessages="on" '),
            (
                "if $syslogseverity <= 4",
                'if $inputname == "rsyslogd" then stop\nif $syslogseverity <= 4',
            ),
        ):
            assert text.count(setting) == 1, setting
            text = text.replace(setting, changed)
        text, marks = re.subn(r'interval="\d+"', f'interval="{mark_every}"', text)
        assert marks == 1
        # imjournal reads only this host's journal. It hands rsyslog a message with its tag, which
        # ends in a colon, and its severity apart, as imfile does.
        text, journals = re.subn(
            r'module\(load="imjournal"[^)]*\)',
            "\n".join(
                f'input(type="imfile" file="{self.journal / severity}" tag="kernel:"'
                f' severity="{severity}")'
                for severity in ("err", "notice")
            ),
            text,
        )
        assert journals == 1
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
def test_a_host_log_line_takes_the_time_it_starts_with_and_its_file_as_a_label(pi):
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=1)
    line = f'{now.isoformat()} daniel-pi0 homelab-updater: status=up a "quoted" back\\slash\ttab'
    before = time.time()
    pi.health.write_text(f"{line}\nno time on this one\n")
    pi.start()
    _wait_for(lambda: len(pi.loki.entries) >= 2, "the host lines")
    (labels, when, text), (_, untimed, _) = pi.loki.entries
    assert labels == {
        "job": "syslog",
        "machine": "daniel-pi0",
        "filename": str(pi.health),
    }
    assert (when, text) == (f"{int(now.timestamp())}000000000", line)
    assert int(untimed) >= int(before) * 10**9


@needs_rsyslogd
def test_an_ssh_sign_in_is_the_only_audit_record_shipped(pi):
    now = int(time.time()) - 60

    def record(kind: str, exe: str, serial: int) -> str:
        return (
            f"type={kind} msg=audit({now}.582:{serial}): pid=1 auid=1000 msg='op=PAM:session_open "
            f'acct="ubuntu" exe="{exe}" addr=192.0.2.7 res=success\'\x1dUID="root"'
        )

    sshd = "/usr/lib/openssh/sshd-session"
    sign_in = record("USER_START", sshd, 3)
    pi.audit.write_text(
        "\n".join(
            [
                record("USER_START", "/usr/sbin/cron", 1),
                record("USER_END", sshd, 2),
                sign_in,
                "",
            ]
        )
    )
    pi.health.write_text(f"{datetime.now(UTC).isoformat()} h t: other\n")
    pi.start()
    _wait_for(lambda: len(pi.loki.entries) >= 2, "the sign-in and the host line")
    [shipped] = [entry for entry in pi.loki.entries if entry[0]["job"] == "audit"]
    labels = {"job": "audit", "machine": "daniel-pi0", "filename": str(pi.audit)}
    assert shipped == (labels, f"{now}582000000", sign_in)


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


def oom_search() -> str:
    """The text HostOutOfMemoryKill looks for in daniel-pi0's journal lines."""
    doc = as_object(yaml_fast.safe_load(RULES.read_text()), RULES.name)
    [expr] = [
        rule["expr"]
        for group in as_object_list(doc["groups"], "groups")
        for rule in as_object_list(group["rules"], "rules")
        if rule.get("alert") == "HostOutOfMemoryKill"
    ]
    [text] = re.findall(r'machine="daniel-pi0"[^}]*} \|= "([^"]+)"', str(expr))
    return text


@needs_rsyslogd
def test_a_kernel_oom_kill_in_the_journal_reads_as_the_alert_searches_for_it(pi):
    (pi.journal / "notice").write_text("a notice stays on the Pi\n")
    (pi.journal / "err").write_text(
        "Out of memory: Killed process 812 (python3) total-vm:96kB\n"
    )
    pi.start()
    _wait_for(lambda: bool(pi.loki.entries), "the kill")
    [(labels, _, line)] = pi.loki.entries
    assert labels == {
        "job": "syslog",
        "machine": "daniel-pi0",
        "filename": f"{pi.health.parent}/journal.log",
    }
    assert oom_search() in line


@needs_rsyslogd
def test_a_quiet_pi_still_sends_a_line(pi):
    """LokiPiLogsSilent fires after 3 hours with no line."""
    pi.start(mark_every=1)
    _wait_for(lambda: bool(pi.loki.entries), "the forwarder's own line")
    assert pi.loki.lines()[0].endswith("rsyslogd: homelab-log-forwarder is running")


def test_the_unit_runs_without_root_or_a_capability_and_ships_enabled(package):
    unit = _text(package, f"{UNITS}/homelab-log-forwarder.service")
    assert f"ExecStart=/usr/sbin/rsyslogd -n -i NONE -f {CONFIG}\n" in unit
    assert "DynamicUser=yes\n" in unit
    assert "CapabilityBoundingSet=\n" in unit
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
