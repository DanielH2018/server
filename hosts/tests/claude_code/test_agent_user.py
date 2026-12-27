#!/usr/bin/env python3
"""A Claude agent's own Unix user reaches nothing of the operator's that it was not handed.

`hosts/components/claude-code` builds the user for the operator's own sessions
(`claude_code_agent_user`). The user exists so a session cannot read
the age key, which decrypts the become password, nor the operator's gh token and ssh keys. Each
test pins one leg of that. A leg that slips fails no deploy: the user still works, only with
more reach than the design gives it.

Run: uv run pytest hosts/tests/claude_code/test_agent_user.py
"""

import re

from _setup_render import CLAUDE_CODE, render_component_text, role_context
from deploy_tools.land_lib.options import HANDOFF_ENV
from dev.fanout_lib.account import AGENT, PROFILE_ENV
from renderer.renderer_lib import host as host_mode


def test_the_packaged_claude_agent_joins_only_the_holder_journal_ssh_and_socket_groups() -> (
    None
):
    """`usermod --groups` sets the whole list, so an added group has to be written into this one."""
    setup = host_mode.render_host("daniel-box").files[
        "/usr/lib/homelab/claude-agent-setup"
    ][0]
    found = re.findall(rb"^groups=\((.*)\)$", setup, re.M)
    assert len(found) == 1
    assert set(found[0].split()) <= {
        b"worktree-holders",
        b"homelab-rootq",
        b"systemd-journal",
        b"ssh-users",
    }
    assert b"sudo" not in found[0]


def test_the_fanouts_agent_account_is_the_user_this_component_builds() -> None:
    settings = role_context(CLAUDE_CODE)
    assert (AGENT.user, AGENT.home, AGENT.checkout, AGENT.prefix, AGENT.author) == (
        settings["claude_code_agent_user"],
        settings["claude_code_agent_user_home"],
        settings["claude_code_agent_user_clone_dir"],
        settings["claude_code_agent_worktree_prefix"],
        settings["claude_code_agent_github_login"],
    )
    profile = render_component_text("claude-code", "agent-user-profile.j2")
    exports = dict(re.findall(r"^export (\w+)=(\S+)$", profile, re.M))
    assert dict(AGENT.environment) == {name: exports[name] for name in PROFILE_ENV}


def test_a_fanout_unit_the_agent_starts_carries_every_export_of_its_login_profile() -> (
    None
):
    """A `systemd-run --user` unit reads no profile, so `account.PROFILE_ENV` forwards each export."""
    # fact: docs/claude/sessions/claude-agent-user.md#The fan-out agent on daniel-server
    exported = set()
    for lander in (True, False):
        profile = render_component_text(
            "claude-code",
            "agent-user-profile.j2",
            {"claude_code_lander_enabled": lander},
        )
        exported |= set(re.findall(r"^export (\w+)=", profile, re.M))
    assert set(PROFILE_ENV) <= exported, (
        "PROFILE_ENV names a variable the profile no longer exports"
    )
    assert exported - set(PROFILE_ENV) == {HANDOFF_ENV}
