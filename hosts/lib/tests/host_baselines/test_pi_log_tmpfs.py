"""What rotates daniel-pi0's process accounting log.

Run: uv run pytest hosts/lib/tests/host_baselines/test_pi_log_tmpfs.py
"""

import re

import _host_packages
import pytest

from reconcile_lib import lines
from renderer.renderer_lib import host as host_mode
from test_pi_tuning_component import (
    ACCT_LOGROTATE,
    _text,
    dropin_problem,
)


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return _host_packages.package("daniel-pi0")


# logrotate.

# acct 6.6.4's /etc/logrotate.d/acct on daniel-pi0's Ubuntu 26.04.
STOCK_ACCT_LOGROTATE = (
    "/var/log/account/pacct {\n\tdaily\n\tcompress\n\tmissingok\n\tnotifempty\n"
    "\tdelaycompress\n\trotate 30\n\tstart 0\n\tcreate\n\tpostrotate\n"
    '\t\trun-parts --regex \'.*\\.hook$\' --arg "$1" --arg "$2"'
    " /etc/acct/hooks.d /usr/share/acct/hooks.d\n\tendscript\n}\n"
)


def test_pacct_rotates_by_size_on_an_hourly_logrotate_run(package):
    """A `daily` check reads the state file on the card, which a tmpfs restore leaves ahead."""
    stanza = STOCK_ACCT_LOGROTATE
    for edit in [e for e in package.lines if e["path"] == ACCT_LOGROTATE]:
        stanza = lines.with_line(stanza, edit)
    body = stanza[: stanza.index("}")]
    assert re.search(r"^\tsize \d+M$", body, re.M), stanza
    assert not re.search(r"^\s*(daily|weekly|monthly)\s*$", stanza, re.M), stanza
    timer = _text(package, "/usr/lib/systemd/system/logrotate.timer.d/50-homelab.conf")
    assert dropin_problem(timer) is None
    assert re.search(r"^OnCalendar=hourly$", timer, re.M)
