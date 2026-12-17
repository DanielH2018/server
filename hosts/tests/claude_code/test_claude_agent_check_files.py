"""The agent user may write its own check files in the textfile directory, and nothing else there.

Run: uv run pytest hosts/tests/claude_code/test_claude_agent_check_files.py
"""

import re

import pytest

from renderer.renderer_lib import host as host_mode

TEXTFILE_DIR = "/var/lib/node-exporter-textfile"
AGENT = "claude"
SETUP = "/usr/lib/homelab/claude-agent-setup"
GROUPS_LINE = re.compile(r"^groups=\((?P<groups>[^)]*)\)$", re.MULTILINE)


def rendered_files(host: str) -> dict[str, str]:
    """The text of every file the host's package ships, by destination path."""
    package = host_mode.render_host(host)
    return {
        dst: body[0].decode(errors="replace") for dst, body in package.files.items()
    }


def tmpfiles_lines(files: dict[str, str]) -> list[list[str]]:
    """Every tmpfiles.d line in `files` for the textfile directory or a file in it."""
    return [
        fields
        for dst, text in files.items()
        if dst.startswith(("/usr/lib/tmpfiles.d/", "/etc/tmpfiles.d/"))
        for line in text.splitlines()
        if line and not line.startswith("#")
        for fields in [line.split()]
        if fields[1] == TEXTFILE_DIR or fields[1].startswith(f"{TEXTFILE_DIR}/")
    ]


def directory_grants(files: dict[str, str]) -> list[str]:
    """Each way the rendered package gives the agent write on the textfile directory itself."""
    lines = tmpfiles_lines(files)
    dir_lines = [f for f in lines if f[1] == TEXTFILE_DIR and f[0] in ("d", "D")]
    if not dir_lines:
        return ["no tmpfiles line declares the directory"]
    agent_groups = {AGENT}
    if m := GROUPS_LINE.search(files.get(SETUP, "")):
        agent_groups |= set(m["groups"].split())
    grants = [
        f"{' '.join(f)}: owner or group is the agent's"
        for f in dir_lines
        if f[3] != "root" or f[4] in agent_groups
    ]
    grants += [
        f"{' '.join(f)}: an ACL line"
        for f in lines
        if f[1] == TEXTFILE_DIR and f[0].rstrip("+") in ("a", "A")
    ]
    grants += [
        f"{dst}: setfacl on the directory"
        for dst, text in files.items()
        if any("setfacl" in line and TEXTFILE_DIR in line for line in text.splitlines())
    ]
    return grants


@pytest.mark.parametrize("host", ["daniel-box", "daniel-server"])
def test_the_agent_gets_no_write_on_the_directory_itself_is_clean(host):
    files = rendered_files(host)
    assert SETUP in files
    assert GROUPS_LINE.search(files[SETUP])
    assert directory_grants(files) == []


def test_a_group_an_acl_or_a_setfacl_on_the_directory_is_flagged():
    clean = {
        "/usr/lib/tmpfiles.d/x.conf": f"d {TEXTFILE_DIR} 2775 root ubuntu -\n",
        SETUP: "groups=(worktree-holders homelab-rootq)\n",
    }
    assert directory_grants(clean) == []
    in_group = {**clean, SETUP: "groups=(worktree-holders ubuntu)\n"}
    acl = {
        **clean,
        "/usr/lib/tmpfiles.d/y.conf": f"a+ {TEXTFILE_DIR} - - - - u:{AGENT}:rwx\n",
    }
    setfacl = {
        **clean,
        "/usr/lib/homelab/z": f"setfacl -m u:{AGENT}:rwx {TEXTFILE_DIR}\n",
    }
    for planted in (in_group, acl, setfacl):
        assert len(directory_grants(planted)) == 1, planted


def test_daniel_box_hands_the_agent_its_transcript_scan_file_and_no_other():
    lines = tmpfiles_lines(rendered_files("daniel-box"))
    granted = [f for f in lines if AGENT in (f[3], f[4])]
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


def test_daniel_server_hands_the_agent_no_check_file():
    lines = tmpfiles_lines(rendered_files("daniel-server"))
    assert [f for f in lines if AGENT in (f[3], f[4])] == []
