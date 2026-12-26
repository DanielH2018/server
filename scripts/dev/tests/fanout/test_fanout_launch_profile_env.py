"""A batch unit carries the launching agent user's login-profile exports.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_launch_profile_env.py
"""

from dev.fanout_lib.account import AGENT, PROFILE_ENV
from dev.fanout_lib.launch import systemd_run_command
from dev.fanout_lib.target import server_target


def test_a_unit_the_agent_starts_carries_its_login_profiles_exports():
    """A unit reads no login profile, so a batch as `claude` lost its prefix and clone."""
    assert {name for name, _ in AGENT.environment} == set(PROFILE_ENV)
    for review in (False, True):
        cmd = systemd_run_command("b", server_target(AGENT), review=review)
        for name, value in AGENT.environment:
            assert f"-p Environment={name}={value} " in cmd
