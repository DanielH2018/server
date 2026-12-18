"""D3.2d's per-key refusals and D5's successors, each run through `cluster_vars.py write` on a fixture tree.

Every test runs the real `sops` against a throwaway age key from `_cluster_vars_fixture.py`.
The digests are literals in the base64 alphabet, never copied from the real `secrets.yml`.

`authelia_k8s_manage_claude_user: false` reaches `write` only as a render that does not
reference the claude-ui digest, so the test of that case drops the key from `Expected`.
`tests/services/authelia/test_authelia_claude_ui_user.py` holds the real render to that.

The placement tests at the end render authelia and zigbee2mqtt in placeholder mode, which
reads `secrets.yml`'s key names and decrypts nothing, and judge made-up values where those
renders place each key.

Run: uv run pytest scripts/secrets_mgmt/tests/test_cluster_vars_write_refusals.py
"""

import re
from dataclasses import replace

import pytest

from _cluster_vars_fixture import EXPECTED, VALUES, make_sops_tree
from secrets_mgmt.cluster_vars import (
    fleet_expected,
    placement_problems,
    url_problems,
    value_refusals,
    write,
)
from secrets_mgmt.cluster_vars_check import Placement, dotenv_pairs

_PREFIX = "$argon2id$v=19$m=65536,t=3,p=4$"
ADMIN = (
    _PREFIX + "QWRtaW5TYWx0Rml4dHVyZQ" + "$" + "a" * 20 + "AdminKeyFixture" + "b" * 8
)
CLAUDE = (
    _PREFIX + "Q2xhdWRlU2FsdEZpeHR1cg" + "$" + "c" * 20 + "ClaudeKeyFixtur" + "d" * 8
)
AGENT = (
    _PREFIX + "QWdlbnRTYWx0Rml4dHVyZQ" + "$" + "e" * 20 + "AgentKeyFixture" + "f" * 8
)

GOOD = {
    "authelia_password_argon2": ADMIN,
    "authelia_claude_password_argon2": CLAUDE,
    "authelia_agent_password_argon2": AGENT,
    "mqtt_password_hash": "$7$abc",
    "mqtt_agent_password_hash": "$7$def",
}
PLACED = replace(EXPECTED, keys=EXPECTED.keys | set(GOOD))
NOT_A_DIGEST = "not an argon2id digest"


@pytest.fixture
def written(tmp_path):
    """A fixture tree after a clean first write of the well-formed set."""
    sops_tree = make_sops_tree(tmp_path, {**VALUES, **GOOD})
    assert write(sops_tree.tree, PLACED, run=sops_tree.run) == 0
    return sops_tree


def test_a_distinct_well_formed_set_and_a_bare_mosquitto_hash_are_clean(tmp_path):
    """The clean half of each refusal below: the same tree with only the bad value swapped."""
    sops_tree = make_sops_tree(tmp_path, {**VALUES, **GOOD})
    assert write(sops_tree.tree, PLACED, run=sops_tree.run) == 0
    held = dotenv_pairs(sops_tree.decrypt(sops_tree.tree.cluster_file))
    assert {k: held[k] for k in GOOD} == GOOD


@pytest.mark.parametrize(
    ("key", "value", "reason"),
    [
        ("authelia_password_argon2", ADMIN.replace("t=3", "t=2"), NOT_A_DIGEST),
        ("authelia_password_argon2", "Digest: " + ADMIN, NOT_A_DIGEST),
        ("authelia_claude_password_argon2", CLAUDE + " ", NOT_A_DIGEST),
        ("authelia_agent_password_argon2", "fixture-plain-password-q4", NOT_A_DIGEST),
        ("authelia_agent_password_argon2", ADMIN, "the same digest as"),
        ("mqtt_password_hash", "user:$7$abc", "holds a `:`"),
        ("mqtt_agent_password_hash", "claude-agent:$7$def", "holds a `:`"),
    ],
    ids=[
        "t=2",
        "Digest-prefix",
        "trailing-space",
        "plaintext",
        "equal",
        "mqtt-colon",
        "mqtt-agent-colon",
    ],
)
def test_a_refused_value_changes_no_file_and_names_only_the_key(
    written, capfd, key, value, reason
):
    written.set_secrets({**VALUES, **GOOD, key: value})
    before = written.snapshot()
    capfd.readouterr()
    assert write(written.tree, PLACED, run=written.run) == 1
    err = capfd.readouterr().err
    assert written.snapshot() == before
    refused = [line.strip() for line in err.splitlines() if reason in line]
    assert any(line.startswith(f"{key}: ") for line in refused), err
    # The whole value, and each salt, key or plaintext run in it.
    for text in [value, *(p for p in re.split(r"[$:]", value) if len(p) > 8)]:
        assert text not in err, f"the refusal printed part of {key}'s value"


def test_two_equal_digests_name_both_keys(tmp_path, capfd):
    sops_tree = make_sops_tree(
        tmp_path, {**VALUES, **GOOD, "authelia_claude_password_argon2": ADMIN}
    )
    assert write(sops_tree.tree, PLACED, run=sops_tree.run) == 1
    err = capfd.readouterr().err
    assert "authelia_password_argon2: holds the same digest as " in err
    assert "authelia_claude_password_argon2: holds the same digest as " in err
    assert not sops_tree.tree.cluster_file.exists()


@pytest.mark.parametrize(("placed", "code"), [(True, 1), (False, 0)])
def test_a_malformed_claude_digest_is_checked_only_when_placed(tmp_path, placed, code):
    """With `authelia_k8s_manage_claude_user` false, the render places no claude-ui digest.

    `tests/services/authelia/test_authelia_claude_ui_user.py` holds the render to that.
    """
    sops_tree = make_sops_tree(
        tmp_path,
        {**VALUES, **GOOD, "authelia_claude_password_argon2": "Digest: plain-x7"},
    )
    keys = PLACED.keys - (set() if placed else {"authelia_claude_password_argon2"})
    assert write(sops_tree.tree, replace(PLACED, keys=keys), run=sops_tree.run) == code


# The issue's measured shapes: a plain scalar that holds the placeholder inside longer text.
REDIS = Placement(
    "redis/config.yaml ConfigMap/redis",
    {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "redis", "namespace": "homelab"},
        "data": {
            "conf": "requirepass ${alpha_one}",
            "url": "redis://:${alpha_one}@redis:6379/0",
        },
    },
    frozenset({"alpha_one"}),
)
WITH_REDIS = replace(EXPECTED, placements=(REDIS,))


@pytest.mark.parametrize(
    "value",
    ["fixture #hash-k3", "fixture: colon-k3"],
    ids=["space-hash", "colon-space"],
)
def test_a_new_value_flux_would_break_in_a_plain_scalar_is_refused(
    tmp_path, capfd, value
):
    sops_tree = make_sops_tree(tmp_path, {**VALUES, "alpha_one": value})
    before = sops_tree.snapshot()
    assert write(sops_tree.tree, WITH_REDIS, run=sops_tree.run) == 1
    err = capfd.readouterr().err
    assert sops_tree.snapshot() == before
    assert "  alpha_one: " in err and "ConfigMap/redis" in err, err
    assert "render_sops_manifests" in err
    for part in [value, *value.split()]:
        assert part not in err, "the refusal printed part of alpha_one's value"


def test_a_live_value_flux_breaks_only_warns_and_a_changed_one_is_refused(
    tmp_path, capfd
):
    live = "fixture #live-k3"
    sops_tree = make_sops_tree(tmp_path, {**VALUES, "alpha_one": live})
    assert write(sops_tree.tree, EXPECTED, run=sops_tree.run) == 0
    capfd.readouterr()
    assert write(sops_tree.tree, WITH_REDIS, run=sops_tree.run) == 0
    err = capfd.readouterr().err
    assert "warning" in err and "  alpha_one: " in err, err
    assert live not in err and "#live-k3" not in err
    sops_tree.set_secrets({**VALUES, "alpha_one": "fixture #changed-k3"})
    assert write(sops_tree.tree, WITH_REDIS, run=sops_tree.run) == 1
    assert "refused" in capfd.readouterr().err


@pytest.fixture(scope="module")
def real_render():
    """authelia's and zigbee2mqtt's placeholder render, each key given a plain-safe value."""
    expected = fleet_expected(["authelia", "zigbee2mqtt"])
    keys = {key for placement in expected.placements for key in placement.keys}
    return expected, {key: f"fixture-{key}" for key in keys}


def _refusals(key: str, value: str, real_render) -> list[str]:
    """Every refusal `write` would print for `key` holding `value` in the real render."""
    expected, values = real_render
    assert any(key in placement.keys for placement in expected.placements), (
        f"the render no longer places {key}, so this test judges nothing"
    )
    values = {**values, key: value}
    lines = value_refusals(values, expected)
    lines += [line for _, line in placement_problems(values, expected)]
    return [line for line in lines if line.startswith(f"{key}: ")]


def test_a_list_valued_key_placed_bare_in_a_config_file_stays_writable(real_render):
    """zigbee2mqtt's config reads `network_key` as a list, so a leading `[` is right."""
    value = "[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]"
    assert _refusals("zigbee_network_key", value, real_render) == []


def test_a_single_quoted_key_holding_a_colon_and_space_stays_writable(real_render):
    """authelia's config places `hmac_secret: '${...}'`, where `: ` and ` #` are text."""
    value = "fixture: hmac #q7"
    assert _refusals("authelia_oidc_hmac_secret", value, real_render) == []


def test_the_real_render_refuses_a_space_hash_where_a_key_stands_in_a_plain_scalar(
    real_render,
):
    expected, values = real_render
    values = {**values, "authelia_redis_password": "fixture #redis-q7"}
    problems = placement_problems(values, expected)
    assert [key for key, _ in problems] == ["authelia_redis_password"]
    assert "Secret/authelia-redis" in problems[0][1]


SHARED = Placement(
    "redis/config.yaml ConfigMap/redis",
    {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "redis", "namespace": "homelab"},
        "data": {"conf": "auth ${alpha_one} ${beta_two}"},
    },
    frozenset({"alpha_one", "beta_two"}),
)


def test_a_sound_change_beside_a_live_value_flux_breaks_in_one_field_is_written(
    tmp_path, capfd
):
    sops_tree = make_sops_tree(tmp_path, {**VALUES, "alpha_one": "fixture #live-k3"})
    assert write(sops_tree.tree, EXPECTED, run=sops_tree.run) == 0
    with_shared = replace(EXPECTED, placements=(SHARED,))
    sops_tree.set_secrets(
        {**VALUES, "alpha_one": "fixture #live-k3", "beta_two": "fixture-rotated-k3"}
    )
    capfd.readouterr()
    assert write(sops_tree.tree, with_shared, run=sops_tree.run) == 0
    err = capfd.readouterr().err
    assert "  alpha_one: " in err, err
    assert "beta_two" not in err, err


HC_PING = Placement(
    "observability/alertmanager-secret.yaml Secret/alertmanager-config",
    {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "alertmanager-config", "namespace": "homelab"},
        "stringData": {"url": "https://hc-ping.com/${alpha_one}/watchdog"},
    },
    frozenset({"alpha_one"}),
)


def test_a_url_reserved_value_inside_a_url_warns_when_live_and_is_refused_when_changed(
    tmp_path, capfd
):
    sops_tree = make_sops_tree(tmp_path, {**VALUES, "alpha_one": "fixture/live@k3"})
    assert write(sops_tree.tree, EXPECTED, run=sops_tree.run) == 0
    with_url = replace(EXPECTED, placements=(HC_PING,))
    capfd.readouterr()
    assert write(sops_tree.tree, with_url, run=sops_tree.run) == 0
    err = capfd.readouterr().err
    assert "warning" in err and "  alpha_one: sits inside a URL" in err, err
    assert "live@k3" not in err and "render_sops_manifests" not in err
    sops_tree.set_secrets({**VALUES, "alpha_one": "fixture?rotated#k3"})
    before = sops_tree.snapshot()
    assert write(sops_tree.tree, with_url, run=sops_tree.run) == 1
    err = capfd.readouterr().err
    assert "refused" in err and "Secret/alertmanager-config" in err, err
    assert "rotated#k3" not in err
    assert sops_tree.snapshot() == before


def test_the_real_render_refuses_a_slash_only_where_it_places_a_key_inside_a_url():
    """longhorn-backup places `r2_bucket` in `s3://${r2_bucket}@auto/longhorn`, and its access
    keys, whose real values can hold `/`, outside any URL."""
    expected = fleet_expected(["longhorn-backup"])
    keys = {key for placement in expected.placements for key in placement.keys}
    assert {"r2_bucket", "r2_secret_access_key"} <= keys
    values = {key: f"fixture/{key}" for key in keys}
    problems = url_problems(values, expected)
    assert {key for key, _ in problems} == {"r2_bucket", "r2_account_id"}
    assert any("BackupTarget/r2" in line for _, line in problems)


def test_the_real_render_refuses_an_ampersand_only_where_it_places_a_key_in_a_query_string():
    """crowdsec places `crowdsec_mapquest_api_key` after the `?` of a MapQuest URL, and
    observability places `healthchecks_ping_key` in a healthchecks URL's path."""
    expected = fleet_expected(["crowdsec", "observability"])
    keys = {key for placement in expected.placements for key in placement.keys}
    assert {"crowdsec_mapquest_api_key", "healthchecks_ping_key"} <= keys
    values = {key: f"fixture&{key}" for key in keys}
    problems = url_problems(values, expected)
    assert {key for key, _ in problems} == {"crowdsec_mapquest_api_key"}
    assert any("Secret/crowdsec-config" in line for _, line in problems)
