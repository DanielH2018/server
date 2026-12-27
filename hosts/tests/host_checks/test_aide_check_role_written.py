"""Every file an installer writes where the AIDE check pages is listed as known.

The check pages on an unpackaged unit, apt source or key, MOTD script, init script or
/usr/local/sbin entry (`PERSIST` in aide-check.sh.j2). `ROLE_WRITTEN` names the units the k3s
installer and snapd write there, so an install does not page.

Run: uv run pytest hosts/tests/host_checks/test_aide_check_role_written.py
"""

import re

from _aide_check_run import SCRIPT
from _shell_render import render_shell_script

# k3s-install.sh rewrites the unit and its environment file on every args or version change;
# snapd adds a mount per snap revision.
INSTALLER_WRITTEN = (
    "/etc/systemd/system/k3s.service",
    "/etc/systemd/system/k3s.service.env",
    "/etc/systemd/system/k3s-agent.service",
    "/etc/systemd/system/k3s-agent.service.env",
    "/etc/systemd/system/snap-snapd-27738.mount",
)


def role_written_pattern() -> re.Pattern[str]:
    body = render_shell_script(
        *SCRIPT,
        overrides={"domain": "example.test", "k3s_metallb_ingress_vip": "10.0.0.240"},
    )
    found = re.search(r"^ROLE_WRITTEN='(.*)'$", body, re.MULTILINE)
    assert found, "aide-check.sh no longer defines ROLE_WRITTEN"
    return re.compile(found.group(1))


def test_the_installers_files_are_listed_as_role_written() -> None:
    pattern = role_written_pattern()
    assert [d for d in INSTALLER_WRITTEN if not pattern.search(d)] == []
