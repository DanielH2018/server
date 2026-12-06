"""The rendered `promote-window-end` timer fires when the no-promotion window ends.

Run: uv run pytest hosts/lib/tests/components/test_promote_window_end_component.py
"""

import re

from _checkout_package import render_daniel_box

from deploy_tools import promotion_window
from deploy_tools.promote_lib import reboot_window
from lib.repo_paths import REPO

TIMER = "/usr/lib/systemd/system/homelab-promote-window-end.timer"
DAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")


def test_the_timer_fires_at_the_minute_promote_yml_s_cron_names(tmp_path):
    package = render_daniel_box(tmp_path, "promote-window-end")
    found = re.findall(
        r"^OnCalendar=(\w{3}) \*-\*-\* (\d\d):(\d\d):00 UTC$",
        package.files[TIMER][0].decode(),
        re.M,
    )
    assert len(found) == 1
    day, hour, minute = found[0]
    cron = promotion_window.end_cron(reboot_window.read_schedule(REPO))
    assert f"{int(minute)} {int(hour)} * * {DAYS.index(day)}" == cron
