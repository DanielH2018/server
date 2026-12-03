"""systemd-tmpfiles-clean removes a gh-quota ledger file nothing has written for KEEP_S.

Run: uv run pytest hosts/components/gh-quota/tests/test_gh_quota_tmpfiles.py
"""

import os
import shutil

import pytest
from gh_quota import KEEP_S
from lib.proc_testing import run

from renderer.renderer_lib import host as host_mode

CONF = "/usr/lib/tmpfiles.d/homelab-gh-quota.conf"
DAY_S = 24 * 3600


def packaged_line(host: str) -> list[str]:
    package = host_mode.render_host(host)
    assert package.activations[CONF] == "tmpfiles"
    text = package.files[CONF][0].decode()
    [line] = [
        line.split() for line in text.splitlines() if line and not line.startswith("#")
    ]
    return line


@pytest.mark.parametrize("host", ["daniel-box", "daniel-server"])
def test_the_ledger_directory_ages_files_by_mtime_over_keep_s(host):
    by, _, age = packaged_line(host)[5].partition(":")
    assert by == "m"
    assert age.endswith("d") and int(age[:-1]) * DAY_S == KEEP_S


def test_a_ledger_unwritten_for_keep_s_is_removed_even_when_read_since(tmp_path):
    tmpfiles = shutil.which("systemd-tmpfiles")
    if tmpfiles is None:
        pytest.skip("systemd-tmpfiles is not installed")
    root = tmp_path / "root"
    ledgers = root / "var/lib/gh-quota"
    ledgers.mkdir(parents=True)
    stale = ledgers / "tok-1a7674eb4ee7@1000.sqlite"
    live = ledgers / "tok-2edb9dd14a9a@1000.sqlite"
    for path in (stale, live):
        path.write_bytes(b"x")
    written = stale.stat().st_mtime
    os.utime(stale, (written, written - KEEP_S - DAY_S))
    conf = tmp_path / "homelab-gh-quota.conf"
    conf.write_text(" ".join(packaged_line("daniel-box")) + "\n")
    run([tmpfiles, f"--root={root}", "--clean", str(conf)], check=True)
    assert not stale.exists()
    assert live.exists()
    assert ledgers.is_dir()
