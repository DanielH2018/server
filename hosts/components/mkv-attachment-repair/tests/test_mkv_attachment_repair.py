"""The installed repair runs end to end, from the files the package ships and nothing else.

`mkvmerge` and `mkvpropedit` are stubs over a text file that holds one font attachment name.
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


# `mkvmerge -J` over the file's text, beside a cover image. Exit 1 is mkvmerge's warning code.
# The text "junk" stands for a file mkvmerge does not recognize, which it also exits 0 on.
_MKVMERGE = """
name=$(cat "$2")
if [ "$name" = junk ]; then
    echo '{"container": {"recognized": false, "supported": false}}'
    exit 0
fi
cat <<EOF
{"container": {"recognized": true, "supported": true},
 "attachments": [{"file_name": "$name", "content_type": "font/otf"},
                 {"file_name": "cover art.jpg", "content_type": "image/jpeg"}]}
EOF
exit 1
"""


def _sweep(tmp_path, videos: dict[str, str]) -> tuple[Path, tuple[bool, str]]:
    """Run the installed repair over `videos`, by file name and attachment name.

    Returns:
        The media directory, and the (ok, msg) the run recorded.
    """
    homelab = _install(tmp_path / "host")
    media = tmp_path / "data" / "media"
    media.mkdir(parents=True)
    for video, attachment in videos.items():
        (media / video).write_text(f"{attachment}\n")
    state = tmp_path / "state.json"
    config = tmp_path / "repair.conf"
    config.write_text(
        f"MKV_ATTACHMENT_STATE_FILE={state}\nHOST_DATA_ROOT={tmp_path / 'data'}\n"
    )
    stubs = fake_bin(
        tmp_path / "bin",
        mkvmerge=_MKVMERGE,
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

    recorded = json.loads(state.read_text())
    return media, (recorded["ok"], recorded["msg"])


def test_the_installed_repair_renames_an_unsafe_attachment_and_records_the_run(
    tmp_path,
):
    media, recorded = _sweep(tmp_path, {"episode.mkv": "Nexa Bold.otf"})

    assert (media / "episode.mkv").read_text() == "Nexa_Bold.otf\n"
    assert recorded == (True, "1 scanned, 1 repaired")


def test_a_file_mkvmerge_does_not_recognize_fails_and_the_sweep_goes_on(tmp_path):
    media, (ok, msg) = _sweep(tmp_path, {"a.mkv": "junk", "b.mkv": "Nexa Bold.otf"})

    assert (media / "b.mkv").read_text() == "Nexa_Bold.otf\n"
    assert not ok
    assert msg.startswith("2 scanned, 1 repaired, 1 FAILED: a.mkv: probe failed:")
