#!/usr/bin/env python3
"""The agent user logs in to the homelab-ui MCP server as its own Authelia account.

daniel-box's host package renders the account's username, password
and the LAN domain into a file only `claude` reads, because the agent has no age key to read
them from SOPS.

Run: uv run pytest hosts/tests/claude_code/test_agent_homelab_ui_login.py
"""

from _helpers import REPO
from lib import yaml_fast
from lib.json_types import as_object, as_object_list

COMPONENT = REPO / "hosts/components/claude-code/component.yml"


def test_the_login_file_is_the_agents_alone_and_never_persisted() -> None:
    component: dict = as_object(
        yaml_fast.safe_load(COMPONENT.read_text()), "component.yml"
    )
    outputs: list[dict] = as_object_list(component["outputs"], "outputs")
    (output,) = [
        o for o in outputs if o["path"].endswith("homelab-ui/credentials.json")
    ]
    assert (output["owner"], output["group"], output["mode"]) == (
        "claude",
        "ubuntu",
        "0600",
    )
    assert output["keys"] == ["authelia_claude_unix_password"]
    assert output["persist"] is False and output["link"] is False
    assert output["format"] == "json", "a quote in the password would break the file"
