#!/usr/bin/env python3
"""Two keys on daniel-box log in to the agent user, for fan-out placement.

The operator's machine key logs in on every host with the agent. The agent's own peer key logs in
on each peer that switches the login on, and the claude-code host component gives the key host's
agent that key and the ssh config.
Each test pins one leg. A leg that slips fails no deploy: the login either stops working,
which `fanout.py place read` reports, or works with more reach than the design gives it.

Run: uv run pytest hosts/tests/claude_code/test_claude_agent_ssh_login.py
"""

from _agent_package import agent_setup_script, render_daniel_server_with
from _setup_render import CLAUDE_CODE, render_component_text
from lib.estate import host_vars
from renderer.renderer_lib import host as host_mode

ROLE = CLAUDE_CODE
AUTHORIZED_KEYS = "/usr/lib/homelab/claude-agent/authorized_keys"
KEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOLDOLDOLDOLDOLDOLDOLDOLDOLDOLDOLDOLDOLD peers"
)


def test_the_operators_key_logs_in_on_each_host_and_the_peer_key_where_it_is_switched_on(
    tmp_path,
) -> None:
    # fact: docs/claude/sessions/claude-agent-user.md#The fan-out agent on daniel-server
    box = host_vars("daniel-box")
    pin = f'from="{box["server_ip"]}",restrict'
    operator = f"{pin} {box['ssh_machine_key']} ubuntu (daniel-box)\n"
    server = render_daniel_server_with(tmp_path, claude_agent_peer_public_key=KEY)
    assert (
        host_mode.render_host("daniel-box").files[AUTHORIZED_KEYS][0].decode()
        == operator
    )
    assert server.files[AUTHORIZED_KEYS][0].decode() == f"{operator}{pin} {KEY}\n"


def test_the_agent_user_lingers_after_it_exists(tmp_path) -> None:
    """A batch started with `systemd-run --user` over ssh dies at logout without linger."""
    setup = agent_setup_script(tmp_path)
    assert 'loginctl enable-linger "$agent" "$operator"' in setup
    # loginctl refuses a user it cannot look up, so the linger comes after usermod.
    assert setup.index("usermod --groups") < setup.index("loginctl enable-linger")


def peer_config(peers: dict[str, bool]) -> str:
    hosts = {
        name: {"server_ip": f"10.0.0.{n}", "claude_agent_ssh_login_enabled": enabled}
        for n, (name, enabled) in enumerate(peers.items(), start=10)
    }
    return render_component_text(
        "claude-code",
        "agent-ssh-config.j2",
        {
            "groups": {"all": list(peers)},
            "hosts": hosts,
            "claude_agent_ssh_key_host": "daniel-box",
            "claude_agent_ssh_key_path": "/var/lib/claude/.ssh/peers_ed25519",
        },
    )


def stanzas(config: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    current = None
    for line in config.splitlines():
        if line.startswith("Host "):
            current = out.setdefault(line.split()[1], {})
        elif current is not None and line.strip() and not line.lstrip().startswith("#"):
            key, value = line.split(None, 1)
            current[key] = value
    return out


def test_the_ssh_config_names_each_enabled_peer_with_the_agent_user() -> None:
    got = stanzas(
        peer_config({"daniel-box": True, "daniel-server": True, "daniel-pi0": False})
    )
    assert list(got) == ["daniel-server"], (
        "the key host and a switched-off peer are out"
    )
    stanza = got["daniel-server"]
    assert stanza["HostName"] == "10.0.0.11"
    assert stanza["User"] == "claude"
    assert stanza["IdentityFile"] == "/var/lib/claude/.ssh/peers_ed25519"
    assert stanza["IdentitiesOnly"] == "yes"
