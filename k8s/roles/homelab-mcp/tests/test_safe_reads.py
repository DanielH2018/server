import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from diagnostics.probe_lib import core
from safe_reads import (
    ToolRefused,
    allowed_hosts_and_origins,
    bearer_token_valid,
    cert_target_allowed,
    container_ref_valid,
    docker_base_or_raise,
    drive_summaries,
    entity_id_valid,
    parse_loki,
    parse_metric,
    parse_targets,
    path_is_denied,
    redact_log_secrets,
    resolve_within_jail,
    strip_container_fields,
    summarize_container_list,
    tls_context,
)


@pytest.mark.parametrize(
    "name",
    [
        "traefik",
        "radarr",
        "homelab-mcp",
        "home-assistant",
        "a",
        "abc123def456",
        "x.y_z",
    ],
)
def test_container_ref_valid_accepts_names(name):
    assert container_ref_valid(name) is True


@pytest.mark.parametrize(
    "name",
    [
        "traefik/json?x=",  # VULN-001 payload: steers container_logs onto the inspect route
        "traefik/json",
        "../etc",
        "a/b",
        "x?y",
        "name%2f",
        "has space",
        "a\x00b",
        "",
        ".leading-dot",
        "-leading-dash",
    ],
)
def test_container_ref_valid_rejects_url_path_chars(name):
    assert container_ref_valid(name) is False


@pytest.mark.parametrize(
    "eid",
    ["light.kitchen", "binary_sensor.front_door", "sensor.cpu_temp_2", "person.dan"],
)
def test_entity_id_valid_accepts_slugs(eid):
    assert entity_id_valid(eid) is True


@pytest.mark.parametrize(
    "eid",
    [
        "../config",  # VULN-002 traversal payload
        "light.kitchen/../config",
        "states",
        "light.kitchen.extra",
        "Light.Kitchen",
        "a.b/c",
        "x?y",
        ".kitchen",
        "light.",
        "",
    ],
)
def test_entity_id_valid_rejects_traversal(eid):
    assert entity_id_valid(eid) is False


def test_strip_container_fields_never_leaks_env():
    inspect = {
        "Name": "/jellyfin",
        "RestartCount": 2,
        "Created": "2026-07-01T00:00:00Z",
        "State": {
            "Status": "running",
            "Running": True,
            "StartedAt": "x",
            "Health": {"Status": "healthy"},
        },
        "Config": {
            "Image": "jellyfin:latest",
            "Env": ["DB_PASSWORD=hunter2", "API_KEY=sk-secret"],
        },
        "Mounts": [{"Source": "/home/ubuntu/secret", "Destination": "/run/secrets"}],
    }
    out = strip_container_fields(inspect)
    blob = json.dumps(out)
    assert "hunter2" not in blob
    assert "sk-secret" not in blob
    assert "Env" not in out and "Config" not in out and "Mounts" not in out
    assert out["name"] == "jellyfin"
    assert out["image"] == "jellyfin:latest"
    assert out["running"] is True
    assert out["health"] == "healthy"
    assert out["restart_count"] == 2


def test_strip_container_fields_tolerates_missing_keys():
    assert strip_container_fields({}) == {
        "name": "",
        "image": None,
        "restart_count": None,
        "created": None,
        "health": None,
        "status": None,
        "running": None,
        "startedat": None,
        "finishedat": None,
        "exit_code": None,
    }


def test_summarize_container_list_projects_allowlist():
    items = [
        {
            "Names": ["/radarr"],
            "Image": "radarr",
            "State": "running",
            "Status": "Up 3h",
            "Labels": {"secret": "x"},
        },
    ]
    rows = summarize_container_list(items)
    assert rows == [
        {"name": "radarr", "image": "radarr", "state": "running", "status": "Up 3h"}
    ]
    assert "Labels" not in rows[0]


def test_parse_metric():
    resp = {
        "data": {
            "result": [
                {
                    "metric": {"__name__": "up", "job": "node"},
                    "value": [1700000000, "1"],
                }
            ]
        }
    }
    assert parse_metric(resp) == [
        {"metric": {"__name__": "up", "job": "node"}, "value": "1"}
    ]


def test_parse_metric_empty():
    assert parse_metric({}) == []


@pytest.mark.parametrize("parse", [parse_metric, parse_targets, parse_loki])
@pytest.mark.parametrize(
    "resp",
    [
        {"data": None},
        {"data": {"result": None, "activeTargets": None}},
        {"data": {"result": [None], "activeTargets": [None]}},
    ],
    ids=["null-data", "null-list", "null-entry"],
)
def test_a_null_envelope_raises_rather_than_reading_as_empty(parse, resp):
    with pytest.raises(ValueError, match="the answer"):
        parse(resp)


def test_parse_targets():
    resp = {
        "data": {
            "activeTargets": [
                {
                    "labels": {"job": "node", "instance": "node-exporter:9100"},
                    "health": "up",
                    "lastError": "",
                },
                {
                    "labels": {"job": "cadvisor", "instance": "cadvisor:8080"},
                    "health": "down",
                    "lastError": "conn refused",
                },
            ]
        }
    }
    rows = parse_targets(resp)
    assert rows[0] == {
        "job": "node",
        "instance": "node-exporter:9100",
        "health": "up",
        "last_error": "",
    }
    assert rows[1]["health"] == "down" and rows[1]["last_error"] == "conn refused"


def test_parse_loki():
    resp = {
        "data": {
            "result": [
                {
                    "stream": {"container": "traefik"},
                    "values": [["1700000000000000000", "hello"]],
                }
            ]
        }
    }
    assert parse_loki(resp) == [
        {
            "labels": {"container": "traefik"},
            "ts": "1700000000000000000",
            "line": "hello",
        }
    ]


@pytest.mark.parametrize(
    "rel",
    [
        "vars/secrets.yml",
        "vars/secrets.yaml",
        "vars/keys.txt",
        "secrets/prod.yml",
        "roles/x/files/host.key",
        "roles/x/files/tls.pem",
        "a/b/backup.age",
        "deploy.agekey",
    ],
)
def test_path_is_denied_blocks_secrets(rel):
    assert path_is_denied(rel) is True


@pytest.mark.parametrize(
    "rel",
    [
        "deploy.yml",
        "roles/containers/traefik/templates/config.yml.j2",
        "hosts/daniel-server/vars.yml",
        "README.md",
    ],
)
def test_path_is_denied_allows_normal_files(rel):
    assert path_is_denied(rel) is False


def test_resolve_within_jail_allows_inside(tmp_path):
    (tmp_path / "roles").mkdir()
    target = tmp_path / "roles" / "main.yml"
    target.write_text("ok")
    assert resolve_within_jail(tmp_path, "roles/main.yml") == target.resolve()


@pytest.mark.parametrize("rel", ["../etc/passwd", "../../secret", "roles/../../escape"])
def test_resolve_within_jail_rejects_traversal(tmp_path, rel):
    with pytest.raises(ValueError, match="path escapes the jail"):
        resolve_within_jail(tmp_path, rel)


def test_resolve_within_jail_rejects_absolute(tmp_path):
    with pytest.raises(ValueError, match="absolute paths are not allowed"):
        resolve_within_jail(tmp_path, "/etc/passwd")


def test_resolve_within_jail_rejects_null_byte(tmp_path):
    with pytest.raises(ValueError, match="path contains null byte"):
        resolve_within_jail(tmp_path, "roles/\x00.yml")


def test_resolve_within_jail_rejects_symlink_escape(tmp_path):
    outside = tmp_path.parent / "outside_secret"
    outside.write_text("leak")
    jail = tmp_path / "jail"
    jail.mkdir()
    (jail / "link").symlink_to(outside)
    with pytest.raises(ValueError, match="path escapes the jail"):
        resolve_within_jail(jail, "link")


def test_resolve_within_jail_rejects_symlink_to_internal_secret(tmp_path):
    # A benignly-named symlink to a denied file inside the jail must not slip past the
    # pre-resolution denylist.
    (tmp_path / "vars").mkdir()
    secret = tmp_path / "vars" / "secrets.yml"
    secret.write_text("SOPS ciphertext")
    (tmp_path / "notes.txt").symlink_to(secret)
    with pytest.raises(ValueError, match="path resolves to a denied file"):
        resolve_within_jail(tmp_path, "notes.txt")


def test_resolve_within_jail_allows_benign_symlink(tmp_path):
    # Symlinks resolving to a non-denied in-jail file stay readable.
    target = tmp_path / "COPYING"
    target.write_text("license")
    (tmp_path / "collection").mkdir()
    (tmp_path / "collection" / "COPYING").symlink_to(target)
    assert resolve_within_jail(tmp_path, "collection/COPYING") == target.resolve()


def test_allowed_hosts_and_origins():
    hosts, origins = allowed_hosts_and_origins("mcp.local.example.com")
    # Exact match, not `in`: see tests/repo/census_rows/test_census_rows_python.py (row `no-host-shaped-membership-literal`)
    assert any(h == "mcp.local.example.com" for h in hosts)
    assert origins == ["https://mcp.local.example.com"]
    assert allowed_hosts_and_origins("") == ([], [])


def test_bearer_token_valid():
    assert bearer_token_valid("Bearer s3cret", "s3cret") is True
    assert bearer_token_valid("Bearer wrong", "s3cret") is False
    assert bearer_token_valid("s3cret", "s3cret") is False
    assert bearer_token_valid(None, "s3cret") is False
    assert bearer_token_valid("Bearer s3cret", "") is False


def test_docker_base_raises_a_named_error_while_dark():
    with pytest.raises(ToolRefused, match="container tools are dark"):
        docker_base_or_raise("")


def test_docker_base_passes_through_when_configured():
    assert (
        docker_base_or_raise("http://docker-proxy:2375") == "http://docker-proxy:2375"
    )


def test_tls_context_states_the_protocol_floor():
    # The TLS floor is stated, not inherited (ADR-0016).
    import ssl

    assert tls_context().minimum_version == ssl.TLSVersion.TLSv1_2


# cert_expiry's host/port reach socket.create_connection; this predicate stops a bearer holder using
# the pod as a TCP-connect oracle.


@pytest.mark.parametrize(
    "host,port",
    [
        ("example.com", 443),
        ("n8n.example.com", 443),
        ("grafana.local.example.com", 443),
        ("N8N.Example.COM.", 443),  # case and a trailing dot are DNS-equivalent
    ],
)
def test_cert_target_under_the_routed_zone_is_clean(host, port):
    assert cert_target_allowed(host, port, "example.com")


@pytest.mark.parametrize(
    "host,port",
    [
        ("evil-example.com", 443),  # suffix match must sit on a label boundary
        ("example.com.evil.net", 443),
        ("10.42.0.7", 443),  # pod IP literal
        ("127.0.0.1", 443),
        ("n8n", 5678),  # a bare in-cluster Service name
        ("n8n.example.com", 5678),  # the right zone on the wrong port
        ("example.com", 80),
        ("", 443),
        ("n8n.example.com/../x", 443),
    ],
)
def test_cert_target_off_the_routed_zone_is_flagged(host, port):
    assert not cert_target_allowed(host, port, "example.com")


def test_cert_target_with_no_zone_configured_admits_nothing():
    """Unset env must fail closed: an empty allowlist is not an absent allowlist."""
    assert not cert_target_allowed("example.com", 443, "")


def test_cert_target_honours_a_second_zone_and_port():
    assert cert_target_allowed(
        "a.other.net", 8443, "example.com, other.net", "443,8443"
    )
    assert not cert_target_allowed("a.other.net", 443, "example.com", "443,8443")


# Prowlarr's key (32 hex chars) and HA's cast token (64), with no entropy for gitleaks.
_APIKEY = "f" * 32
_TORZNAB = (
    f"Torznab failed: http://prowlarr:9696/21/api?t=tvsearch&apikey={_APIKEY}&limit=100"
)


def test_parse_loki_redacts_the_torznab_apikey():
    """A `query_logs` row over a *arr line shipped before the Alloy stage."""
    resp = {
        "data": {
            "result": [{"stream": {"container": "sonarr"}, "values": [["1", _TORZNAB]]}]
        }
    }
    [row] = parse_loki(resp)
    assert _APIKEY not in row["line"]
    assert row["line"] == _TORZNAB.replace(_APIKEY, "<redacted>")


def test_redact_log_secrets_covers_the_cast_refresh_token():
    token = "f" * 64
    out = redact_log_secrets(f"cast failed: {{'refresh_token': '{token}'}}")
    assert out == "cast failed: {'refresh_token': '<redacted>'}"


# Made-up log lines, each holding `_FAKE` where a value must not print. The name rows come from
# the original's own lists, so a name added there is compared here.
_FAKE = "f" * 40
_REDACTED_LINES = [
    f"cast failed: {{'refresh_token': '{_FAKE}'}}",
    f"GET /download?x=1apikey={_FAKE}",
    f"POST https://discord.com/api/webhooks/1111111111/{_FAKE}/slack",
    f'"RequestPath":"/api/webhook/{_FAKE}","RouterName":"ha"',
    f"Generated new AUTH_SECRET: {_FAKE}",
    *(
        f'"RequestPath":"/rest/ping?c=app&{name}={_FAKE}"'
        for name in core.SUBSONIC_REST_PARAMS
    ),
    f'"RequestPath":"/rest/ping?c=app\\u0026p={_FAKE}"',
    f"announce failed: https://tracker.example/{_FAKE}/announce",
    f"announce failed: https://tracker.example/announce.php/{_FAKE}",
    f"magnet:?tr=https%3A%2F%2Ftracker.example%2Fannounce%2F{_FAKE}",
    f"/login?next=%2Fcb%3Ftoken%3D{_FAKE}%26x%3D1",
    f'"/cb?x=1\\u0026code={_FAKE}\\u0026y=2"',
    *(
        f"GET /api/x?a=1&{name}={_FAKE}&page=2"
        for name in sorted({*core.SECRET_NAME_PARTS, *core._SECRET_NAMES})
    ),
    f"GET /api/x?Access_Token={_FAKE}",
]
_PRINTED_LINES = [
    "cast failed: {'client_id': None, 'refresh_token': None}",
    '"RequestPath":"/api/items?p=2&sortKey=date"',
    "announce ok: https://tracker.example/announce",
    "WARNING (Thread-5) [pychromecast] Connection reset by peer",
]


@pytest.mark.parametrize("line", _REDACTED_LINES)
def test_both_redaction_copies_remove_the_same_value(line):
    out = redact_log_secrets(line)
    assert _FAKE not in out
    assert out == core.redact_log_secrets(line)


@pytest.mark.parametrize("line", _PRINTED_LINES)
def test_both_redaction_copies_print_an_ordinary_line(line):
    assert redact_log_secrets(line) == line == core.redact_log_secrets(line)


JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(),
    lambda inner: (
        st.lists(inner, max_size=3)
        | st.dictionaries(st.text(max_size=6), inner, max_size=3)
    ),
    max_leaves=8,
)


@given(
    token=st.text(min_size=1),
    sent=st.text(),
    shape=st.sampled_from(["absent", "raw", "bearer-other", "bearer-exact"]),
)
def test_bearer_token_valid_never_raises_and_accepts_only_the_exact_token(
    token, sent, shape
):
    header = {
        "absent": None,
        "raw": sent,
        "bearer-other": f"Bearer {sent}",
        "bearer-exact": f"Bearer {token}",
    }[shape]
    assert bearer_token_valid(header, token) is (header == f"Bearer {token}")


ROW = st.fixed_dictionaries(
    {}, optional={key: JSON for key in ("metric", "value", "stream", "values")}
)


@pytest.mark.parametrize("parse", [parse_metric, parse_loki])
@given(row=ROW)
def test_a_malformed_upstream_row_raises_value_error_or_parses(parse, row):
    try:
        rows = parse({"data": {"result": [row]}})
    except ValueError:
        return
    assert isinstance(rows, list)


def _drive(name: str, value: str, host: str = "daniel-box", **labels: str) -> dict:
    return {
        "metric": {
            "__name__": f"smartctl_device{name}",
            "instance": host,
            "device": "nvme0",
            **labels,
        },
        "value": value,
    }


def test_drive_summaries_give_one_row_per_host_and_device():
    rows = [
        _drive("", "1", "daniel-server", model_name="SHPP41-500GM"),
        _drive("_smart_status", "0", "daniel-server"),
        _drive("", "1", model_name="CT1000E100SSD8"),
        _drive("_smart_status", "1"),
        _drive("_power_on_seconds", "12866400"),
        _drive("_temperature", "40", temperature_type="current"),
        _drive("_percentage_used", "5"),
    ]
    assert drive_summaries(rows) == [
        {
            "host": "daniel-box",
            "device": "nvme0",
            "model": "CT1000E100SSD8",
            "smart_passed": True,
            "power_on_hours": 3574,
            "temp_celsius": 40,
            "percentage_used": 5,
        },
        {
            "host": "daniel-server",
            "device": "nvme0",
            "model": "SHPP41-500GM",
            "smart_passed": False,
        },
    ]
