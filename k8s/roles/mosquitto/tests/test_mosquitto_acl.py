"""The broker's ACL gives the shared login every topic and the agent login only Z2M's.

Each test renders the mosquitto role with sentinel logins and reads the `mosquitto-config`
Secret back. `admits` applies MQTT's wildcard rules to the rendered `topic` lines, so a test
asks the question the broker asks: may this user read or write this topic.

Run: uv run pytest k8s/roles/mosquitto/tests/test_mosquitto_acl.py
"""

from _k8s_render import render_texts
from lib import yaml_fast
from lib.json_types import as_object

SHARED = "sentinel-shared-user"
AGENT = "sentinel-agent-user"
LOGINS = {
    "mqtt_username": SHARED,
    "mqtt_password_hash": "$7$sentinel-shared-hash",
    "mqtt_agent_username": AGENT,
    "mqtt_agent_password_hash": "$7$sentinel-agent-hash",
}
DEVICE = "Aqara FP300"


def _rendered() -> dict:
    """The `mosquitto-config` Secret's stringData."""
    docs = [
        doc
        for _role, _name, text in render_texts(LOGINS, only=frozenset({"mosquitto"}))
        for doc in yaml_fast.safe_load_all(text)
        if isinstance(doc, dict)
    ]
    (secret,) = [d for d in docs if d.get("kind") == "Secret"]
    return as_object(secret["stringData"], "stringData")


def _grants(acl: str) -> dict[str, list[tuple[str, str]]]:
    """Each user's (access, pattern) pairs, in file order."""
    grants: dict[str, list[tuple[str, str]]] = {}
    user = None
    for line in acl.splitlines():
        if line.startswith("user "):
            user = line.removeprefix("user ")
            grants[user] = []
        elif line.startswith("topic "):
            assert user is not None, line
            access, pattern = line.removeprefix("topic ").split(" ", 1)
            grants[user].append((access, pattern))
    return grants


def _matches(pattern: str, topic: str) -> bool:
    want, have = pattern.split("/"), topic.split("/")
    for i, level in enumerate(want):
        if level == "#":
            return True
        if i >= len(have) or (level != "+" and level != have[i]):
            return False
    return len(want) == len(have)


def admits(acl: str, user: str, access: str, topic: str) -> bool:
    return any(
        _matches(pattern, topic)
        for granted, pattern in _grants(acl).get(user, [])
        if granted in (access, "readwrite")
    )


def test_the_shared_login_keeps_every_topic_and_the_broker_reads_the_acl() -> None:
    data = _rendered()
    acl = data["aclfile"]
    assert "acl_file /mosquitto/config/aclfile" in data["mosquitto.conf"]
    for access in ("read", "write"):
        for topic in (
            f"zigbee2mqtt/{DEVICE}",
            "zigbee2mqtt/bridge/request/permit_join",
            "homeassistant/status",
        ):
            assert admits(acl, SHARED, access, topic), (access, topic)
    assert data["passwordfile"].splitlines() == [
        f"{SHARED}:$7$sentinel-shared-hash",
        f"{AGENT}:$7$sentinel-agent-hash",
    ]


def test_the_agent_login_admits_each_topic_set_device_option_touches() -> None:
    # fact: .claude/skills/z2m-device-setting/SKILL.md#Who runs it
    acl = _rendered()["aclfile"]
    assert admits(acl, AGENT, "write", f"zigbee2mqtt/{DEVICE}/set")
    assert admits(acl, AGENT, "read", f"zigbee2mqtt/{DEVICE}")
    for bridge in ("device/options", "device/reporting/configure"):
        assert admits(acl, AGENT, "write", f"zigbee2mqtt/bridge/request/{bridge}")
        assert admits(acl, AGENT, "read", f"zigbee2mqtt/bridge/response/{bridge}")


def test_the_agent_login_cannot_forge_state_or_reach_other_trees() -> None:
    # fact: .claude/skills/z2m-device-setting/SKILL.md#Who runs it
    acl = _rendered()["aclfile"]
    for access, topic in (
        ("write", f"zigbee2mqtt/{DEVICE}"),
        ("write", "zigbee2mqtt/bridge/response/device/options"),
        ("write", "homeassistant/status"),
        ("read", "homeassistant/status"),
        ("read", "zigbee2mqtt/bridge/state"),
        ("write", "zigbee2mqtt/Room/Lamp/set"),
    ):
        assert not admits(acl, AGENT, access, topic), (access, topic)
