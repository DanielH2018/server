"""The agent user may write its own check files in the textfile directory, and nothing else there.

Run: uv run pytest hosts/tests/claude_code/test_claude_agent_check_files.py
"""

import pytest

from renderer.renderer_lib import host as host_mode

TEXTFILE_DIR = "/var/lib/node-exporter-textfile"
AGENT = "claude"


def textfile_lines(host: str) -> list[list[str]]:
    """Every tmpfiles.d line the host's package ships for the textfile directory or a file in it."""
    package = host_mode.render_host(host)
    return [
        fields
        for dst, action in package.activations.items()
        if action == "tmpfiles"
        for line in package.files[dst][0].decode().splitlines()
        if line and not line.startswith("#")
        for fields in [line.split()]
        if fields[1] == TEXTFILE_DIR or fields[1].startswith(f"{TEXTFILE_DIR}/")
    ]


def test_daniel_box_hands_the_agent_its_transcript_scan_file_and_no_other():
    granted = [f for f in textfile_lines("daniel-box") if AGENT in (f[3], f[4])]
    assert granted == [
        [
            "f",
            f"{TEXTFILE_DIR}/claude-transcript-scan@{AGENT}.prom",
            "0644",
            AGENT,
            AGENT,
            "-",
        ]
    ]


@pytest.mark.parametrize("host", ["daniel-box", "daniel-server"])
def test_the_agent_gets_no_write_on_the_directory_itself(host):
    dir_lines = [f for f in textfile_lines(host) if f[1] == TEXTFILE_DIR]
    assert dir_lines
    assert all(
        f[0] == "d" and f[3] == "root" and AGENT not in f[4:5] for f in dir_lines
    )


def test_daniel_server_hands_the_agent_no_check_file():
    assert [f for f in textfile_lines("daniel-server") if AGENT in (f[3], f[4])] == []
