"""The by-hand case's check that the Pi's log forwarder ships a log under its real sandbox.

homelab-log-forwarder.service runs as a dynamic user with no capability and its own AppArmor
profile. If its user may not read a log, or the profile lacks a rule, the unit stays active and
ships nothing, or outlasts its stop until systemd kills it. The unit tests run rsyslogd without the sandbox, so this check runs the installed
unit: a host log, a sign-in in auditd's log with the owner and mode auditd gives it, a warning in the
journal, and an HTTPS server under the push URL's name that stands in for Loki.
"""

import base64
import shlex
import sys
import time
from datetime import UTC, datetime
from os.path import dirname
from urllib.parse import urlsplit

from validate.validate_lib.host_container import Container, expect

UNIT = "homelab-log-forwarder.service"
PROFILE = "homelab-log-forwarder"
CONFIG = "/usr/lib/homelab/homelab-log-forwarder.conf"
LOG_DIR = "/var/log/pi-health"
LOG = f"{LOG_DIR}/sandbox-probe.log"
# A file beside the log, and one elsewhere on the host, that the unit has no use for.
OFF_LIMITS = (f"{LOG_DIR}/sandbox-probe.status", "/etc/shadow")
AUDIT_LOG = "/var/log/audit/audit.log"
JOURNAL = "the journal"
# None holds a slash or a quote, which rsyslog escapes in the body it pushes.
LINE = "a line under the sandbox"
SIGN_IN = "hostname=signed-in"
WARNING = "a warning under the sandbox"
SHIPPED = {LOG: LINE, AUDIT_LOG: SIGN_IN, JOURNAL: WARNING}
PUSHED = "/run/loki-stub.pushed"
STUB = f"""import http.server, ssl
class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        with open("{PUSHED}", "ab") as out:
            out.write(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(204)
        self.end_headers()
tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
tls.load_cert_chain("/run/loki-stub.crt", "/run/loki-stub.key")
server = http.server.HTTPServer(("127.0.0.1", 443), Handler)
server.socket = tls.wrap_socket(server.socket, server_side=True)
server.serve_forever()
"""


def unpushed(pushed: str) -> list[str]:
    """The logs whose line is in none of the bodies the stand-in Loki took."""
    return [log for log, line in SHIPPED.items() if line not in pushed]


def problems(
    pushed: str, label: str, opened: dict[str, bool], stopped: str
) -> list[str]:
    """What is wrong with a forwarder that ran under its sandbox.

    Args:
        pushed: Every body the stand-in Loki took.
        label: The AppArmor label of the running rsyslogd.
        opened: Whether a root process under the profile could open each path.
        stopped: The unit's `Result` after a stop.
    """
    found = [f"{UNIT} pushed no line of {log}" for log in unpushed(pushed)]
    if not label.startswith(PROFILE):
        found.append(f"{UNIT} runs as {label.strip()!r}, not under {PROFILE}")
    if stopped != "success":
        found.append(f"{UNIT} ended its stop with the result {stopped!r}")
    found += [f"{PROFILE} refuses {log}" for log in (LOG, AUDIT_LOG) if not opened[log]]
    found += [f"{PROFILE} admits {path}" for path in OFF_LIMITS if opened[path]]
    return found


def _write(path: str, text: str) -> str:
    """A shell command that writes `text` to `path`."""
    return f"printf %s {shlex.quote(base64.b64encode(text.encode()).decode())} | base64 -d > {path}"


def _start_loki(c: Container) -> None:
    """Serve the push URL's own name over TLS inside `c`, with a certificate `c` trusts."""
    url = next(
        word for word in c.read(CONFIG).split() if word.startswith("https://loki-")
    )
    name = urlsplit(url).hostname
    c.ok(
        f"echo '127.0.0.1 {name}' >> /etc/hosts"
        " && openssl req -x509 -newkey rsa:2048 -nodes -days 1 -keyout /run/loki-stub.key"
        f" -out /run/loki-stub.crt -subj /CN=loki-stub -addext subjectAltName=DNS:{name}"
        " && cat /run/loki-stub.crt >> /etc/ssl/certs/ca-certificates.crt"
        f" && {_write('/run/loki-stub.py', STUB)}"
        " && systemd-run --unit=loki-stub python3 /run/loki-stub.py"
    )


def _confined(c: Container, command: str) -> bool:
    """Whether bash runs `command` as root under the forwarder's profile."""
    return (
        c.sh(
            f"aa-exec -p {PROFILE} -- /usr/bin/bash -c {shlex.quote(command)}"
        ).returncode
        == 0
    )


def expect_forwarder_ships(c: Container) -> None:
    """The installed forwarder pushes a line of each log it ships, and its profile holds.

    Raises:
        CaseFailed: A log's line did not arrive within 60 seconds, the profile admits or refuses the
            wrong file, or the unit did not stop when asked.
    """
    _start_loki(c)
    now = datetime.now(UTC)
    entry = f"{now:%Y-%m-%dT%H:%M:%SZ} probe: {LINE}\n"
    sign_in = (
        f"type=USER_START msg=audit({now.timestamp():.3f}:1): "
        f'exe="/usr/lib/openssh/sshd-session" {SIGN_IN}\n'
    )
    c.ok(
        f"install -d {LOG_DIR} && {_write(LOG, entry)} && chmod 0644 {LOG}"
        f" && install -d -g adm -m 0750 {dirname(AUDIT_LOG)}"
        f" && {_write('/run/sign-in', sign_in)} && cat /run/sign-in >> {AUDIT_LOG}"
        f" && chown root:adm {AUDIT_LOG} && chmod 0640 {AUDIT_LOG}"
        f" && echo ok > {OFF_LIMITS[0]} && systemctl restart {UNIT}"
    )
    deadline = time.monotonic() + 60
    while unpushed(pushed := c.read(PUSHED)) and time.monotonic() < deadline:
        # A forwarder with no cursor skips what the journal held before it started.
        c.ok(f"logger -p user.warning {shlex.quote(WARNING)}")
        time.sleep(1)
    label = c.sh(
        f"cat /proc/$(systemctl show -P MainPID {UNIT})/attr/apparmor/current"
    ).stdout
    opened = {
        path: _confined(c, f": < {path}") for path in (LOG, AUDIT_LOG, *OFF_LIMITS)
    }
    # systemd kills a unit that outlasts its stop, and `Result` then reads `timeout`.
    c.ok(f"systemctl stop {UNIT}")
    stopped = c.sh(f"systemctl show -P Result {UNIT}").stdout.strip()
    c.ok(f"systemctl start {UNIT}")
    found = problems(pushed, label, opened, stopped)
    # The helper runs these two only when Loki refuses a push.
    _confined(c, "sleep 0 && logger -p daemon.warning -t confined probe")
    if "probe" not in c.sh("journalctl -q -t confined").stdout:
        found.append(f"{PROFILE} refuses the helper's sleep or logger")
    if found:
        print(
            c.sh(f"journalctl -q -n 40 -u {UNIT}; dmesg | grep {PROFILE}").stdout,
            file=sys.stderr,
        )
    expect(not found, "; ".join(found))
