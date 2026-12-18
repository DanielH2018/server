"""A Claude session reads the broker's scoped MQTT login from a host-package output.

Neither the agent user nor `ubuntu` on daniel-server holds an age key, so
`scripts/z2m/set_device_option.sh` reads the login the claude-code component renders instead
of decrypting `secrets/secrets.yml`.

Run: uv run pytest hosts/tests/claude_code/test_agent_mqtt_login.py
"""

from _helpers import REPO
from _setup_render import CLAUDE_CODE, render_component_text
from lib import yaml_fast
from lib.json_types import as_object, as_object_list

SCRIPT = REPO / "scripts" / "z2m" / "set_device_option.sh"


def _output() -> dict:
    spec = as_object(
        yaml_fast.safe_load((CLAUDE_CODE / "component.yml").read_text()),
        "component.yml",
    )
    (output,) = [
        o
        for o in as_object_list(spec["outputs"], "outputs")
        if o["src"] == "templates/agent-mqtt-credentials.json.j2"
    ]
    return output


def test_the_login_is_readable_by_the_agent_and_ubuntu_and_nobody_else() -> None:
    # fact: .claude/skills/z2m-device-setting/SKILL.md#Who runs it
    output = _output()
    assert (output["owner"], output["group"], output["mode"]) == (
        "claude",
        "ubuntu",
        "0640",
    )
    assert output["keys"] == ["mqtt_agent_username", "mqtt_agent_password"]
    assert output["persist"] is False and output["format"] == "json"


def test_the_script_reads_the_path_the_package_links() -> None:
    assert f"Z2M_MQTT_LOGIN:-{_output()['path']}" in SCRIPT.read_text()


def test_the_file_carries_the_scoped_username_and_password() -> None:
    rendered = render_component_text(
        "claude-code",
        "agent-mqtt-credentials.json.j2",
        {"mqtt_agent_username": "sentinel-user", "mqtt_agent_password": 'p"w'},
    )
    assert yaml_fast.safe_load(rendered) == {
        "username": "sentinel-user",
        "password": 'p"w',
    }
