"""The claude-code host package, rendered with host_vars overrides, for the agent-user tests."""

from pathlib import Path

import yaml
from lib import yaml_fast
from lib.estate import Inventory
from lib.inventory_lists import host_vars_file
from lib.json_types import as_object
from lib.render_guard import copy_host_files
from renderer.renderer_lib import host as host_mode

SETUP = "/usr/lib/homelab/claude-agent-setup"


def render_daniel_server_with(tmp_path: Path, **overrides: object):
    """The daniel-server package rendered with `overrides` laid over its host_vars."""
    host_vars = copy_host_files(tmp_path / "hosts")
    path = host_vars_file("daniel-server", host_vars)
    path.write_text(
        yaml.safe_dump(
            {
                **as_object(yaml_fast.safe_load(path.read_text()), "host vars"),
                **overrides,
            }
        )
    )
    return host_mode.render_host(
        "daniel-server", inventory=Inventory(host_vars=host_vars)
    )


def agent_setup_script(tmp_path: Path, **overrides: object) -> str:
    """The text of `claude-agent-setup` in the daniel-server package with `overrides`."""
    package = render_daniel_server_with(tmp_path, **overrides)
    return package.files[SETUP][0].decode()
