"""The installed repair runs end to end, from the files the package ships and nothing else.

`ffprobe` and `mkvpropedit` are stubs over a text file that holds one attachment name.
"""

import json
import os
import shutil
import sys
from pathlib import Path

import yaml

from lib.proc_testing import fake_bin, path_with, run
from lib.repo_paths import REPO

COMPONENTS = REPO / "hosts" / "components"
INSTALL_DIR = "usr/lib/homelab"


def _install(root: Path) -> Path:
    """Copy the Python files this component and host-lib ship; return `/usr/lib/homelab`."""
    for component in (COMPONENTS / "mkv-attachment-repair", COMPONENTS / "host-lib"):
        spec = yaml.safe_load((component / "component.yml").read_text())
        for entry in spec["files"]:
            if not entry["dst"].endswith(".py"):
                continue
            source = (
                REPO / "hosts" / "lib" / entry["lib"]
                if "lib" in entry
                else component / entry["src"]
            )
            target = root / entry["dst"].lstrip("/")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    return root / INSTALL_DIR


def test_the_installed_repair_renames_an_unsafe_attachment_and_records_the_run(
    tmp_path,
):
    homelab = _install(tmp_path / "host")
    video = tmp_path / "data" / "media" / "episode.mkv"
    video.parent.mkdir(parents=True)
    video.write_text("Nexa Bold.otf\n")
    state = tmp_path / "state.json"
    config = tmp_path / "repair.conf"
    config.write_text(
        "ARR_DISCORD_WEBHOOK_URL=\n"
        f"MKV_ATTACHMENT_STATE_FILE={state}\n"
        f"HOST_DATA_ROOT={tmp_path / 'data'}\n"
    )
    stubs = fake_bin(
        tmp_path / "bin",
        ffprobe='for arg; do :; done\ncat "$arg"\n',
        mkvpropedit='echo "$3" > "$1"\n',
    )
    env = {
        **{k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
        "PYTHONPATH": str(homelab),
        "PATH": path_with(stubs),
        "MKV_ATTACHMENT_CONFIG": str(config),
    }

    run(
        [
            sys.executable,
            str(homelab / "mkv-attachment-repair" / "mkv_attachment_repair.py"),
        ],
        cwd=tmp_path,
        env=env,
        check=True,
    )

    assert video.read_text() == "Nexa_Bold.otf\n"
    recorded = json.loads(state.read_text())
    assert (recorded["ok"], recorded["msg"]) == (True, "1 scanned, 1 repaired")
