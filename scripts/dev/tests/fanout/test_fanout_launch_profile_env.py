"""A batch unit carries the launching agent user's login-profile exports.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_launch_profile_env.py
"""

from dev.fanout_lib.launch import PROFILE_ENV, systemd_run_command


AGENT_PROFILE = {
    "CLAUDE_WORKTREE_PREFIX": "claude",
    "RUN_HOOK_PROJECT_DIR": "/var/lib/claude/server",
    "RUN_HOOK_UV": "/var/lib/claude/.local/bin/uv",
}


def test_a_unit_the_agent_starts_carries_its_login_profiles_exports():
    """A unit reads no login profile, so a batch as `claude` lost its prefix and clone."""
    assert set(AGENT_PROFILE) == set(PROFILE_ENV)
    for review in (False, True):
        cmd = systemd_run_command(
            "b", home="/var/lib/claude", review=review, env=AGENT_PROFILE
        )
        for name, value in AGENT_PROFILE.items():
            assert f"-p Environment={name}={value} " in cmd


def test_a_unit_the_operator_starts_carries_none_of_them():
    cmd = systemd_run_command("b", home="/home/ubuntu", env={})
    assert not [name for name in PROFILE_ENV if name in cmd]
    assert "-p Environment=HOME=/home/ubuntu -p RuntimeMaxSec=" in cmd
