"""`value_rules.refusals`: the values each reader cannot take, and the ones it can.

The digests are literals in the base64 alphabet, never copied from a real secret. The tests at
the end render a few roles in placeholder mode, which reads the secrets' names and decrypts
nothing, and judge made-up values where those renders place each key.

Run: uv run pytest scripts/secrets_mgmt/tests/test_value_rules.py
"""

import re

import pytest

from secrets_mgmt.cluster_use import ClusterUse, Placement, cluster_use
from secrets_mgmt.value_rules import refusals

ADMIN = (
    "$argon2id$v=19$m=65536,t=3,p=4$QWRtaW5TYWx0Rml4dHVyZQ$"
    + "a" * 20
    + "AdminKeyFixture"
    + "b" * 8
)
NOT_A_DIGEST = "not an argon2id digest"


def _placed(*names: str) -> ClusterUse:
    return ClusterUse(keys=frozenset(names))


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("authelia_password_argon2", ADMIN),
        ("mqtt_password_hash", "$7$abc"),
        ("mqtt_agent_password_hash", "$7$def"),
    ],
)
def test_a_well_formed_value_is_clean(name, value):
    assert refusals(name, value, False, _placed(name)) == []


@pytest.mark.parametrize(
    ("name", "value", "reason"),
    [
        ("authelia_password_argon2", ADMIN.replace("t=3", "t=2"), NOT_A_DIGEST),
        ("authelia_password_argon2", "Digest: " + ADMIN, NOT_A_DIGEST),
        ("authelia_claude_password_argon2", ADMIN + " ", NOT_A_DIGEST),
        ("authelia_agent_password_argon2", "fixture-plain-password-q4", NOT_A_DIGEST),
        ("mqtt_password_hash", "user:$7$abc", "holds a `:`"),
        ("mqtt_agent_password_hash", "claude-agent:$7$def", "holds a `:`"),
    ],
    ids=[
        "t=2",
        "Digest-prefix",
        "trailing-space",
        "plaintext",
        "mqtt-colon",
        "mqtt-agent-colon",
    ],
)
def test_a_value_its_app_would_misread_is_refused_and_not_printed(name, value, reason):
    [line] = refusals(name, value, False, _placed(name))
    assert line.startswith(f"{name}: ") and reason in line
    # The whole value, and each salt, key or plaintext run in it.
    for text in [value, *(p for p in re.split(r"[$:]", value) if len(p) > 8)]:
        assert text not in line, f"the refusal printed part of {name}'s value"


def test_an_argon2_digest_no_render_places_is_not_judged():
    """With `authelia_k8s_manage_claude_user` false, the render places no claude-ui digest.

    `tests/services/authelia/test_authelia_claude_ui_user.py` holds the render to that.
    """
    name = "authelia_claude_password_argon2"
    assert refusals(name, "Digest: plain-x7", False, ClusterUse()) == []


def _config_map(value: str) -> ClusterUse:
    """A render whose one ConfigMap field `conf` is `value`."""
    keys = frozenset(re.findall(r"\$\{(\w+)\}", value))
    document = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "redis", "namespace": "homelab"},
        "data": {"conf": value},
    }
    where = "redis/config.yaml ConfigMap/redis"
    return ClusterUse(keys=keys, placements=(Placement(where, document, keys),))


@pytest.mark.parametrize(
    ("value", "how"),
    [("fixture #hash-k3", "changed"), ("fixture: colon-k3", "build")],
    ids=["space-hash", "colon-space"],
)
def test_a_value_flux_would_break_in_a_plain_scalar_is_refused(value, how):
    use = _config_map("requirepass ${alpha_one}")
    [line] = refusals("alpha_one", value, False, use)
    assert line.startswith("alpha_one: ") and "ConfigMap/redis" in line and how in line
    for part in [value, *value.split()]:
        assert part not in line, "the refusal printed part of alpha_one's value"
    assert refusals("alpha_one", "fixture-hash-k3", False, use) == []


def test_a_url_reserved_character_is_refused_inside_a_url_alone():
    inside = _config_map("https://hc-ping.com/${alpha_one}/watchdog")
    [line] = refusals("alpha_one", "fixture/k3", False, inside)
    assert line.startswith("alpha_one: sits inside a URL in ") and "k3" not in line
    assert refusals("alpha_one", "fixture/k3", False, _config_map("${alpha_one}")) == []


@pytest.fixture(scope="module")
def sign_in_and_zigbee():
    return cluster_use(["authelia", "zigbee2mqtt"])


def _in_the_render(name: str, value: str, use: ClusterUse) -> list[str]:
    assert name in use.keys, f"the render no longer places {name}"
    return refusals(name, value, False, use)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        # zigbee2mqtt reads `network_key` as a list, so a leading `[` is right.
        ("zigbee_network_key", "[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]"),
        # authelia's config single-quotes this one, where `: ` and ` #` are text.
        ("authelia_oidc_hmac_secret", "fixture: hmac #q7"),
    ],
)
def test_the_real_render_takes_yaml_syntax_where_it_is_text(
    sign_in_and_zigbee, name, value
):
    assert _in_the_render(name, value, sign_in_and_zigbee) == []


def test_the_real_render_refuses_a_space_hash_where_a_key_stands_in_a_plain_scalar(
    sign_in_and_zigbee,
):
    found = _in_the_render(
        "authelia_redis_password", "fixture #redis-q7", sign_in_and_zigbee
    )
    assert any("Secret/authelia-redis" in line for line in found)


def test_the_real_render_refuses_a_slash_only_where_it_places_a_key_inside_a_url():
    """longhorn-backup places `r2_bucket` in `s3://${r2_bucket}@auto/longhorn`, and its access
    keys, whose real values can hold `/`, outside any URL."""
    use = cluster_use(["longhorn-backup"])
    [line] = _in_the_render("r2_bucket", "fixture/bucket", use)
    assert "BackupTarget/r2" in line
    assert _in_the_render("r2_secret_access_key", "fixture/key", use) == []


def test_the_real_render_refuses_an_ampersand_only_where_it_places_a_key_in_a_query_string():
    """crowdsec places `crowdsec_mapquest_api_key` after the `?` of a MapQuest URL, and
    observability places `healthchecks_ping_key` in a healthchecks URL's path."""
    use = cluster_use(["crowdsec", "observability"])
    [line] = _in_the_render("crowdsec_mapquest_api_key", "fixture&key", use)
    assert "Secret/crowdsec-config" in line
    assert _in_the_render("healthchecks_ping_key", "fixture&key", use) == []
