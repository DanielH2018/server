"""`ui_mcp.sh` starts the host's Google Chrome with its sandbox on, or starts no server.

Each test runs the wrapper with `NODE_BIN` pointing at stub `playwright-mcp` and `uv` binaries.
The stub `uv` passes the session check, so no login is minted and nothing reaches the network.
"""

import json
import os
import subprocess

from lib.proc_testing import write_exec
from lib.repo_paths import REPO

WRAPPER = REPO / "scripts" / "diagnostics" / "ui_mcp.sh"


def launch(tmp_path) -> tuple[subprocess.CompletedProcess, list[str]]:
    node_bin = tmp_path / "bin"
    log = tmp_path / "calls.log"
    write_exec(node_bin / "playwright-mcp", f'#!/bin/sh\necho "$*" >> "{log}"\n')
    write_exec(node_bin / "uv", "#!/bin/sh\necho example.test\n")
    env = {
        **os.environ,
        "NODE_BIN": str(node_bin),
        "CHROME": str(tmp_path / "chrome"),
        "XDG_RUNTIME_DIR": str(tmp_path),
    }
    result = subprocess.run(
        ["bash", str(WRAPPER)], env=env, capture_output=True, text=True, timeout=60
    )
    return result, log.read_text().splitlines() if log.exists() else []


def test_the_server_gets_the_hosts_chrome_with_its_sandbox_on(tmp_path):
    write_exec(tmp_path / "chrome", "#!/bin/sh\n")
    result, [call] = launch(tmp_path)
    assert result.returncode == 0, result.stderr
    config = json.loads((tmp_path / "claude-ui-mcp/playwright-mcp.json").read_text())
    options = config["browser"]["launchOptions"]
    assert call.startswith("--config ")
    assert options["executablePath"] == str(tmp_path / "chrome")
    assert options["chromiumSandbox"] is True
    assert not [arg for arg in options["args"] if "sandbox" in arg]


def test_a_host_without_chrome_starts_no_server(tmp_path):
    result, calls = launch(tmp_path)
    assert result.returncode != 0
    assert "google-chrome-stable" in result.stderr
    assert calls == []
