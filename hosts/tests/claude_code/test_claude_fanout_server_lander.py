#!/usr/bin/env python3
"""claude-fanout-server-lander runs its rule in a checkout its own user can read.

The rule is `scripts/dev/fanout_lib/autoland.py`, tested in
`scripts/dev/tests/fanout_status/test_fanout_autoland.py`.

Run: uv run pytest hosts/tests/claude_code/test_claude_fanout_server_lander.py
"""

import re

from _setup_render import render_component_text


def test_the_command_runs_in_a_checkout_the_operator_owns_not_the_agents_clone():
    # On daniel-box the agent's clone is not writable by `ubuntu`, and git refuses it as "dubious
    # ownership".
    unit = render_component_text(
        "claude-code",
        "claude-fanout-server-lander.service.j2",
        {
            "claude_code_agent_user_clone_dir": "/var/lib/claude/server",
            "claude_code_operator_checkout": "/home/ubuntu/server",
        },
    )
    assert "/var/lib/claude/server" not in unit
    assert re.search(r"^WorkingDirectory=/home/ubuntu/server$", unit, re.M)
