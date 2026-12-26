"""The census row holding host programs to their units' own log stream, never `logger`."""

import re
from types import MappingProxyType

from _row_table import Census, Subject, lines_matching, tracked

_LOGGER_CALL = re.compile(r"^(?!\s*#)(?:.*[^\w-])?logger\s+(?:-|<<<)")
_PY_LOGGER_ARGV = re.compile(r"""^(?!\s*#).*["'](?:/usr/bin/)?logger(?:["']|\s+-)""")


def _logger_calls(subject: Subject) -> list[str]:
    pattern = _PY_LOGGER_ARGV if subject.rel.endswith(".py") else _LOGGER_CALL
    return lines_matching(pattern)(subject)


HOST_SCRIPTS_LOG_TO_THEIR_UNITS_STREAM = Census(
    name="host-scripts-log-to-their-units-stream",
    reason=(
        "A short-lived `logger` process often exits before journald reads its cgroup, so "
        "its line carries the tag but no `_SYSTEMD_UNIT`, and `journalctl -u` and "
        "`systemctl status` show the unit failing with no cause (#11137). A script a unit "
        "runs writes its lines to stderr, which the unit's stream keeps under its "
        "SyslogIdentifier. A Python program can also send them to the syslog socket itself "
        "through `lib/syslog_socket.py:send`. An allowed file is one whose stderr reaches no "
        "unit's journal."
    ),
    files=lambda: [
        rel
        for rel in tracked("hosts/components/*", "scripts/deploy_tools/*.py")
        if "/tests/" not in rel and not rel.endswith(".md")
    ],
    offence=_logger_calls,
    red=(
        Subject("a.sh.j2", 'logger -t disk-health "status=${STATUS} ${MSG}"'),
        Subject("a.sh", '  || logger -p daemon.notice -t x "write failed"'),
        Subject("a.sh", "printf '%s\\n' \"$OUT\" | logger -t aide"),
        Subject("a.service", "ExecStartPost=/bin/sh -c 'x || logger -t y \"z\"'"),
        Subject("a.py", 'subprocess.run(["logger", "-t", "deploy-ui", line])'),
        Subject("a.py", "    ['/usr/bin/logger', '-t', tag, message],"),
        Subject("a.py", 'subprocess.run("logger -t x hello", shell=True)'),
    ),
    green=(
        Subject("a.sh", 'echo "status=${STATUS} ${MSG}" >&2'),
        Subject(
            "a.sh",
            "# A cron that pipes into `logger -t aide` reports logger's exit",
        ),
        Subject("a.sh", "journal_logger_tag=x"),
        Subject("a.py", "logger = logging.getLogger(__name__)"),
        Subject("a.py", 'logger.info("status=%s", status)'),
        Subject("a.py", '    """Not via `logger`: the wrapper reads stderr."""'),
    ),
    min_matches=492,
    must_find=frozenset(
        {
            "hosts/components/check-lib/files/homelab-check-lib.sh",
            "hosts/components/k3s-host-checks/templates/disk-health.sh.j2",
            "hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_writes.py",
            "hosts/components/k3s-host-checks/files/longhorn_backup_health.py",
            "scripts/deploy_tools/land_lib/tools.py",
        }
    ),
    allow=MappingProxyType(
        {
            "hosts/components/aide-scan/templates/aide-check.sh.j2": (
                "`--accept` runs by hand under no unit, and its one `logger` line is the "
                "journal's record that someone accepted a new baseline"
            ),
            "hosts/components/hypervisor/templates/etcd-restore-drill-vm.sh.j2": (
                "its rehearsal and bootstrap modes run by hand under tags of their own, "
                "and each line it logs is also echoed to the unit's stdout or stderr"
            ),
            "hosts/components/pi-log-forwarder/log-forwarder-push.sh": (
                "rsyslogd's omprog action runs it, reads its stdout as protocol and discards "
                "its stderr"
            ),
        }
    ),
)
