"""The census rows holding host programs to their units' own log stream, never `logger`."""

import re
from types import MappingProxyType

from _row_table import Census, Subject, lines_matching, tracked

_LOGGER_CALL = re.compile(r"^(?!\s*#)(?:.*[^\w-])?logger\s+(?:-|<<<)")
_PY_LOGGER_ARGV = re.compile(r"""^(?!\s*#).*["'](?:/usr/bin/)?logger(?:["']|\s+-)""")

HOST_SCRIPTS_LOG_TO_THEIR_UNITS_STREAM = Census(
    name="host-scripts-log-to-their-units-stream",
    reason=(
        "A short-lived `logger` process often exits before journald reads its cgroup, so "
        "its line carries the tag but no `_SYSTEMD_UNIT`, and `journalctl -u` and "
        "`systemctl status` show the unit failing with no cause (#11137). A script a unit "
        "runs writes its lines to stderr, which the unit's stream keeps under its "
        "SyslogIdentifier. An allowed file is one whose stderr reaches no unit's journal."
    ),
    files=lambda: [
        rel
        for rel in tracked("hosts/components/*")
        if "/tests/" not in rel and not rel.endswith((".md", ".py"))
    ],
    offence=lines_matching(_LOGGER_CALL),
    red=(
        Subject("a.sh.j2", 'logger -t disk-health "status=${STATUS} ${MSG}"'),
        Subject("a.sh", '  || logger -p daemon.notice -t x "write failed"'),
        Subject("a.sh", "printf '%s\\n' \"$OUT\" | logger -t aide"),
        Subject("a.service", "ExecStartPost=/bin/sh -c 'x || logger -t y \"z\"'"),
    ),
    green=(
        Subject("a.sh", 'echo "status=${STATUS} ${MSG}" >&2'),
        Subject(
            "a.sh",
            "# A cron that pipes into `logger -t aide` reports logger's exit",
        ),
        Subject("a.sh", "journal_logger_tag=x"),
    ),
    min_matches=480,
    must_find=frozenset(
        {
            "hosts/components/check-lib/files/homelab-check-lib.sh",
            "hosts/components/k3s-host-checks/templates/disk-health.sh.j2",
            "hosts/components/pi-compose/compose-adopt",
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
            "hosts/components/pi-peer-backup-target/pi-peer-backup-shell.sh": (
                "an ssh forced command: its stderr goes to the remote client, not a journal"
            ),
        }
    ),
)

HOST_PYTHON_LOGS_TO_ITS_UNITS_STREAM = Census(
    name="host-python-logs-to-its-units-stream",
    reason=(
        "The Python half of host-scripts-log-to-their-units-stream: a `logger` child is "
        "short-lived, so its line can lose `_SYSTEMD_UNIT` and drop out of `journalctl -u`. "
        "A host program writes to stderr, hands its lines to a wrapper that does, or sends "
        "them to the syslog socket itself, as the lander's `land_lib/tools.py:syslog` does."
    ),
    files=lambda: [
        rel
        for rel in tracked("hosts/components/*.py", "scripts/deploy_tools/*.py")
        if "/tests/" not in rel
    ],
    offence=lines_matching(_PY_LOGGER_ARGV),
    red=(
        Subject("a.py", 'subprocess.run(["logger", "-t", "deploy-ui", line])'),
        Subject("a.py", "    ['/usr/bin/logger', '-t', tag, message],"),
        Subject("a.py", 'subprocess.run("logger -t x hello", shell=True)'),
    ),
    green=(
        Subject("a.py", "logger = logging.getLogger(__name__)"),
        Subject("a.py", 'logger.info("status=%s", status)'),
        Subject("a.py", '    """Not via `logger`: the wrapper reads stderr."""'),
    ),
    min_matches=40,
    must_find=frozenset(
        {
            "hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_writes.py",
            "hosts/components/k3s-host-checks/files/longhorn_backup_health.py",
            "scripts/deploy_tools/land_lib/tools.py",
        }
    ),
    allow=MappingProxyType(
        {
            "scripts/deploy_tools/flux_host.py": (
                "its deploy annotation still runs `logger`; #11323 moves it to the socket"
            ),
        }
    ),
)
