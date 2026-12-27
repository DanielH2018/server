"""Run a rendered host check against the repo's check library, with stubs in front of PATH."""

import os
import re
from pathlib import Path

from _helpers import REPO
from lib.proc_testing import fake_bin, run, write_exec

CHECK_LIB = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"


def deadline(script: str) -> str:
    [found] = re.findall(r"^DEADLINE_S=(\d+)$", script, re.M)
    return found


def run_host_check(
    tmp_path: Path,
    script: str,
    check: str,
    stubs: dict[str, str],
    *args: str,
    **env: str,
) -> tuple[int, str, dict[str, str]]:
    """Run `script` once, writing its textfile under `tmp_path / "textfile"`.

    Returns (exit code, stdout, every unlabelled `homelab_*` series of `check` by name).
    """
    textfile = tmp_path / "textfile"
    textfile.mkdir(exist_ok=True)
    result = run(
        [str(write_exec(tmp_path / "check.sh", script)), *args],
        env={
            **os.environ,
            "HOMELAB_LIB_DIR": str(CHECK_LIB.parent),
            "TEXTFILE_DIR": str(textfile),
            **env,
        },
        stub_bin=fake_bin(tmp_path / "bin", **stubs),
    )
    prom = (textfile / f"{check}.prom").read_text()
    series = re.findall(rf'^(homelab_\w+)\{{check="{check}"\}} (\d+)$', prom, re.M)
    return result.returncode, result.stdout, dict(series)
