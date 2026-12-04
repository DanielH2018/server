"""Send one syslog line from this process, so journald files it under the caller's unit.

WHY NOT `logger`. A `logger` child can exit before journald reads its cgroup. The line then
keeps its tag but loses `_SYSTEMD_UNIT`, and `journalctl -u <unit>` misses it. On daniel-server
on 2026-12-04, 4 of 20 `logger` lines from a one-shot unit carried no unit, while 20 of 20
datagrams the process sent to `/dev/log` itself kept it (#11318, #11323).

`HOMELAB_SYSLOG_SOCKET` moves the socket for a test. `scripts/deploy_tools/tests/conftest.py`
aims it at an unbound path for every test in that directory.

Run: imported only, by `deploy_tools/land_lib/tools.py` and `deploy_tools/flux_host.py`.
"""

import os
import socket

# The socket `send` writes to, and the env var that moves it for a test.
SYSLOG_SOCKET = "/dev/log"
SYSLOG_SOCKET_ENV = "HOMELAB_SYSLOG_SOCKET"


def send(tag: str, line: str) -> None:
    """Send `line` to syslog under `tag`, as one datagram from this process.

    `<13>` is user.notice, because journald stores nothing below notice. Raises OSError when
    the socket refuses the line.
    """
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.settimeout(10)
        sock.sendto(
            f"<13>{tag}[{os.getpid()}]: {line}".encode(),
            os.environ.get(SYSLOG_SOCKET_ENV, SYSLOG_SOCKET),
        )
