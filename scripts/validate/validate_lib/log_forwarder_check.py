"""The by-hand case's check that the Pi's log forwarder ships a log under its real sandbox.

homelab-log-forwarder.service runs as a dynamic user with one capability and its own AppArmor
profile. If the capability does not reach rsyslogd, or the profile lacks a rule, the unit stays
active and ships nothing. The unit tests run rsyslogd with neither, so this check runs the
installed unit: a container log with Docker's modes, and an HTTPS server under the push URL's name
that stands in for Loki.
"""

import base64
import json
import shlex
import sys
import time
from datetime import UTC, datetime
from urllib.parse import urlsplit

from validate.validate_lib.host_container import Container, expect

UNIT = "homelab-log-forwarder.service"
PROFILE = "homelab-log-forwarder"
CONFIG = "/usr/lib/homelab/homelab-log-forwarder.conf"
CONTAINER_DIR = "/var/lib/docker/containers/abc"
LOG = f"{CONTAINER_DIR}/abc-json.log"
# A file beside the log, and one elsewhere on the host, that the unit has no use for.
OFF_LIMITS = (f"{CONTAINER_DIR}/config.v2.json", "/etc/shadow")
LINE = "a line under the sandbox"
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


def problems(pushed: str, label: str, opened: dict[str, bool]) -> list[str]:
    """What is wrong with a forwarder that ran under its sandbox.

    Args:
        pushed: Every body the stand-in Loki took.
        label: The AppArmor label of the running rsyslogd.
        opened: Whether a root process under the profile could open each path.
    """
    found = []
    if LINE not in pushed:
        found.append(f"{UNIT} pushed no container line")
    if not label.startswith(PROFILE):
        found.append(f"{UNIT} runs as {label.strip()!r}, not under {PROFILE}")
    if not opened[LOG]:
        found.append(f"{PROFILE} refuses {LOG}")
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
    """The installed forwarder pushes a container's log line, and its profile holds.

    Raises:
        CaseFailed: No line arrived within 60 seconds, or the profile admits or refuses the
            wrong file.
    """
    _start_loki(c)
    entry = {
        "log": f"{LINE}\n",
        "stream": "stdout",
        "attrs": {"tag": "abc"},
        "time": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}",
    }
    config = OFF_LIMITS[0]
    c.ok(
        f"install -d -m 0710 /var/lib/docker /var/lib/docker/containers {CONTAINER_DIR}"
        f" && {_write(LOG, json.dumps(entry, separators=(',', ':')) + chr(10))}"
        f" && chmod 0640 {LOG} && echo '{{}}' > {config} && chmod 0600 {config}"
        f" && systemctl restart {UNIT}"
    )
    deadline = time.monotonic() + 60
    while LINE not in (pushed := c.read(PUSHED)) and time.monotonic() < deadline:
        time.sleep(1)
    label = c.sh(
        f"cat /proc/$(systemctl show -P MainPID {UNIT})/attr/apparmor/current"
    ).stdout
    opened = {path: _confined(c, f": < {path}") for path in (LOG, *OFF_LIMITS)}
    found = problems(pushed, label, opened)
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
