"""A batch unit carries the launching agent user's login-profile exports.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_launch_profile_env.py
"""

from dev.fanout_lib.account import AGENT, OWN, PROFILE_ENV
from dev.fanout_lib.launch import systemd_run_command
from dev.fanout_lib.target import server_target


def test_a_unit_the_agent_starts_carries_its_login_profiles_exports():
    """A unit reads no login profile, so a batch as `claude` lost its prefix and clone."""
    assert {name for name, _ in AGENT.environment} == set(PROFILE_ENV)
    for review in (False, True):
        cmd = systemd_run_command("b", server_target(AGENT), review=review)
        for name, value in AGENT.environment:
            assert f"-p Environment={name}={value} " in cmd


def test_a_unit_the_operator_starts_carries_none_of_them():
    cmd = systemd_run_command("b")
    assert not [name for name in PROFILE_ENV if name in cmd]
    assert f"-p Environment=HOME={OWN.home} -p RuntimeMaxSec=" in cmd
