"""Runs homepage's rendered custom.js under node, for the guards over what it does.

The script exports its functions instead of starting them when it finds a `module`, so each guard
passes a harness that calls one with a fake document and window.
"""

import json
import shutil
import subprocess

import pytest

from _homepage_config import config_files

needs_node = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)

_LOAD = """
const m = { exports: {} };
new Function("module", require("fs").readFileSync(0, "utf8"))(m);
"""


def run_custom_js(harness: str, *args: str):
    """What `harness` prints, parsed as JSON.

    Args:
        harness: node code that finds the script's functions on `m.exports`.
        args: strings the harness reads from `process.argv[1]` onwards.
    """
    result = subprocess.run(
        ["node", "-e", _LOAD + harness, "--", *args],
        input=config_files()["custom.js"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        pytest.fail(f"node failed: {result.stderr.strip()[:800]}")
    return json.loads(result.stdout)
