"""pull-pi-peers.sh reports down when the backup copy holds no usable `wg-easy.db`.

wg-easy v15 keeps every peer in that database, so two other files are enough for the file-count
floor and restore no VPN client. The whole script runs here with a stub `rsync` that writes the
pulled files into its destination, the last argument.

Run: uv run pytest tests/services/pi_peer_backup/test_pi_peer_backup_missing_database.py
"""

import os
import shlex

import pytest
from _helpers import K8S_ROLES
from lib.proc_testing import fake_bin, path_with, run

SCRIPT_PATH = K8S_ROLES / "pi-peer-backup/files/pull-pi-peers.sh"
FULL = {"wg0.conf": "conf", "wg0.json": "json", "wg-easy.db": "sqlite"}


def _pull(tmp_path, files: dict[str, str]):
    """Run the script with `rsync` delivering `files`."""
    writes = "".join(
        f'printf %s {shlex.quote(text)} > "$dest/{name}"\n'
        for name, text in files.items()
    )
    stubs = fake_bin(
        tmp_path / "bin",
        rsync=f'#!/bin/sh\nfor dest in "$@"; do :; done\nmkdir -p "$dest"\n{writes}',
    )
    env = dict(os.environ)
    env.pop("HC_PING_URL", None)
    env |= {
        "PATH": path_with(stubs, env=env),
        "HOME": str(tmp_path / "home"),
        "HOSTNAME": "pi-peer-backup-29312345-x7k2q",
        "PI_SRC": "ubuntu@192.0.2.1:/src/",
        "PEERS_DIR": str(tmp_path / "peers"),
    }
    return run(["bash", str(SCRIPT_PATH)], env=env)


@pytest.mark.parametrize(
    "files",
    [
        {name: text for name, text in FULL.items() if name != "wg-easy.db"},
        FULL | {"wg-easy.db": ""},
    ],
    ids=["missing", "empty"],
)
def test_a_pull_without_a_usable_database_reports_down(tmp_path, files):
    result = _pull(tmp_path, files)
    assert result.returncode == 1, result.stderr
    assert "status=down pulled but wg-easy.db is missing or empty" in result.stdout


def test_a_pull_of_all_three_files_reports_up(tmp_path):
    result = _pull(tmp_path, FULL)
    assert result.returncode == 0, result.stderr
    assert "status=up pulled 3 peer file(s) from daniel-pi" in result.stdout
